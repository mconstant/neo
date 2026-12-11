"""Generate feasible cases, execute each, and independently measure feasible-pair coverage."""
import itertools
import json
import tempfile
from importlib.metadata import version
from pathlib import Path

from allpairspy import AllPairs
from browser import browser_journey

MODEL = Path(__file__).with_name("model.json")


def load():
    model = json.loads(MODEL.read_text())
    if model["strength"] != 2 or model["generator"] != "allpairspy==" + version("allpairspy"):
        raise ValueError("Unsupported strength or generator version")
    return model


def valid(row, model):
    return not any(all(row.get(k) == v for k, v in rule.items()) for rule in model["forbidden"])


def generate(model):
    params = model["parameters"]
    rows = AllPairs(list(params.values()), filter_func=lambda values: valid(dict(zip(params, values)), model))
    return [dict(zip(params, row, strict=True)) for row in rows]


def pairs(rows):
    return {tuple(sorted(pair)) for row in rows for pair in itertools.combinations(row.items(), 2)}


def cover(root, stop_file=None):
    model = load()
    params = model["parameters"]
    universe = [dict(zip(params, values, strict=True)) for values in itertools.product(*params.values())]
    feasible = pairs(row for row in universe if valid(row, model))
    cases = generate(model)
    if cases != json.loads(MODEL.with_name("cases.json").read_text()):
        raise ValueError("Generated cases differ from versioned input")
    passed = []
    results = []
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    private = tempfile.TemporaryDirectory(dir=root)
    stop = Path(private.name) / "stop"
    stop.touch(exist_ok=False)
    try:
        for case in cases:
            if stop_file and stop_file.exists():
                return dict(status="stopped", rows=results)
            suite = case["suite"] == "enabled"
            recording = case["video"] == "default"
            stopped = case["stop"] == "stopped"
            ready = case["runner"] == "available"
            result = browser_journey(root, suite, recording, stop if stopped else None, ready)
            if stopped:
                expected = ("stopped", "not_applicable")
            elif not suite:
                expected = ("disabled", "not_applicable")
            elif not ready:
                expected = ("blocked", "unavailable")
            else:
                expected = ("passed", "verified" if recording else "disabled")
            success = (result["status"], result["video"]) == expected
            if success:
                passed.append(case)
            results.append(dict(case=case, outcome=result, matches_expected=success))
    finally:
        private.cleanup()
    generated, executed = pairs(cases), pairs(passed)
    status = "passed" if generated == executed == feasible and len(passed) == len(cases) else "failed"
    return dict(status=status, feasible=len(feasible), generated=len(generated), executed=len(executed),
                missing_generated=sorted(feasible - generated), missing_executed=sorted(feasible - executed),
                rows=results)
