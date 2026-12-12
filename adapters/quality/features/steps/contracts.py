from pathlib import Path
import json
import subprocess
import sys

from behave import given, when, then


@given("a registered project suite and a new stateful annotation capability")
def stateful_fixture(c):
    c.root = Path(c.directory.name)
    c.suite = c.root / "features"
    steps = c.suite / "steps"
    steps.mkdir(parents=True)
    c.record = {"default": False, "stateful": True}
    c.old = {"version": 1, "features": {}}
    c.new = {"version": 1, "features": {"annotations": c.record}}
    c.names = {"baseline": "Write an existing entry", "off": "Edit without annotations",
               "on": "Read an enabled annotation", "roundtrip": "Recover annotation and baseline edits"}
    c.mapping = {"stateful": True, **c.names}
    c.contracts = {"version": 1, "features": {"annotations": c.mapping}}
    (c.suite / "annotations.feature").write_text("""Feature: Annotations
  Scenario: Write an existing entry
    Then baseline text persists
  Scenario: Edit without annotations
    Then off mode writes ordinary text
  Scenario: Read an enabled annotation
    Then enabled mode persists the user's note
  Scenario: Recover annotation and baseline edits
    Then both edits survive toggling the same store off on off on
""")
    (steps / "entries.py").write_text("""from behave import then
from pathlib import Path
from tempfile import TemporaryDirectory
import json

def edit(path, enabled, text, annotation=None):
    document = json.loads(path.read_text()) if path.exists() else {}
    document['text'] = text
    if enabled and annotation is not None:
        document['annotation'] = annotation
    path.write_text(json.dumps(document))
    return json.loads(path.read_text())

@then('baseline text persists')
def baseline(context):
    with TemporaryDirectory() as directory:
        path = Path(directory) / 'entry'
        path.write_text(json.dumps({'text': 'old'}))
        assert json.loads(path.read_text()) == {'text':'old'}

@then('off mode writes ordinary text')
def off(context):
    with TemporaryDirectory() as directory:
        assert edit(Path(directory)/'entry', False, 'one', 'ignored') == {'text':'one'}

@then("enabled mode persists the user's note")
def on(context):
    with TemporaryDirectory() as directory:
        assert edit(Path(directory)/'entry', True, 'one', 'note')['annotation'] == 'note'

@then('both edits survive toggling the same store off on off on')
def roundtrip(context):
    with TemporaryDirectory() as directory:
        store = Path(directory)/'entry'
        edit(store, False, 'old')
        edit(store, True, 'old', 'note')
        edit(store, False, 'new', 'ignored')
        assert edit(store, True, 'new') == {'text':'new', 'annotation':'note'}
""")


@given("the project {gap}")
def contract_gap(c, gap):
    c.expected = "annotations"
    if gap == "omits the new capability contract":
        del c.contracts["features"]["annotations"]
    elif gap == "changes the default without a contract":
        c.old["features"]["annotations"] = {**c.record, "default": True}
        c.contracts["features"].clear()
    elif gap == "removes the feature and its contract":
        c.old, c.new = c.new, c.old
        c.contracts["features"].clear()
    elif gap == "omits the stateful roundtrip":
        del c.mapping["roundtrip"]
    elif gap == "uses one scenario for two modes":
        c.mapping["on"] = c.mapping["off"]
    elif gap == "names a nonexistent enabled scenario":
        c.mapping["on"] = "Not implemented"
    elif gap == "skips its enabled scenario":
        (c.suite / "environment.py").write_text(
            "def before_scenario(context, scenario):\n"
            "    if scenario.name == 'Read an enabled annotation': scenario.skip('prerequisite missing')\n")
        c.expected = "Read an enabled annotation"
    elif gap == "omits stateful handling after retirement":
        c.old, c.new = c.new, c.old
        c.mapping["stateful"] = False
        del c.mapping["roundtrip"]


@when("the capability contract gate runs")
def contract_gate(c):
    tool = Path(__file__).resolve().parents[2] / "feature_contract.py"
    command = [sys.executable, "-I", str(tool), "--suite", str(c.suite)]
    for name, doc in (("previous", c.old), ("current", c.new), ("contracts", c.contracts)):
        path = c.root / (name + ".json")
        path.write_text(json.dumps(doc))
        command.extend(["--" + name, str(path)])
    c.receipt_path = c.root / "receipt.json"
    c.process = subprocess.run([*command, "--receipt", str(c.receipt_path)], capture_output=True, text=True)


@then("the receipt identifies the passed baseline, disabled, enabled and same-store roundtrip")
def contract_pass(c):
    assert c.process.returncode == 0, c.process.stderr
    receipt = json.loads(c.receipt_path.read_bytes())
    assert receipt["status"] == "passed"
    feature = receipt["features"]["annotations"]
    assert feature["change"] == "added"
    assert {k: v["scenario"] for k, v in feature["modes"].items()} == c.names
    assert all(v["steps"] > 0 for v in feature["modes"].values())


@then("the release gate blocks with a concrete explanation")
def contract_block(c):
    assert c.process.returncode and c.expected in c.process.stderr, c.process.stderr
    assert json.loads(c.receipt_path.read_bytes())["status"] == "blocked"
