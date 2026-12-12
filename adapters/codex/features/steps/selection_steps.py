import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import time

from behave import given, when, then
from control import Control, git
import selection


OFF = {"formatter": False, "annotations": False}
ON = {**OFF, "formatter": True}
ENV = "local-development"


@given("a trusted selection checker for an optional formatter and annotations")
def checker(c):
    # Use the same trusted policy layout as Home with a separately installed runner.
    config = c.root / "config"
    config.mkdir()
    for f in c.root.glob("*.json"):
        f.rename(config / f.name)
    c.ctrl.config = config
    d = c.root / "pilot"
    d.mkdir()
    driver = d / "validate.py"
    driver.write_text("""import json, sys, time
from pathlib import Path
r = json.load(sys.stdin)
data = Path(r['checkout']).parent
with (data / 'runs').open('a') as log: log.write(r['fingerprint']+'\\n')
if r['flags']['formatter'] and (data/'slow').is_file():
    (data/'started').touch()
    time.sleep(20)
out = Path('sample.txt')
out.write_text('a b' if r['flags']['formatter'] else 'a  b')
expected = 'a b' if r['flags']['formatter'] else 'a  b'
g = {k:'passed' if out.read_text()==expected else 'failed' for k in r['gates']}
if r['flags']['formatter'] and (data/'reject').is_file(): g['workflow']='blocked'
print(json.dumps({'fingerprint':r['fingerprint'],'gates':g,'evidence':{'observed':out.read_text()}}))
""")
    p = config / "features.json"
    catalog = json.loads(p.read_text())
    for k in OFF:
        catalog["features"][k] = {"default": False, "requires": [], "off": "no change"}
    catalog["features"]["formatter"]["conflicts"] = ["annotations"]
    p.write_text(json.dumps(catalog))
    p = config / "one.json"
    policy = json.loads(p.read_text())
    policy["principals"]["tester"].append("feature-select")
    policy["principals"]["reviewer"] = ["feature-attest", "status"]
    policy["selection"] = {
        "features": list(OFF),
        "gates": ["workflow"],
        "driver_sha256": hashlib.sha256(driver.read_bytes()).hexdigest(),
    }
    p.write_text(json.dumps(policy))
    c.policy = p
    c.select = lambda choices: selection.select(c.ctrl, "one", ENV, choices)


@when("I open the feature checklist")
def inspect(c):
    c.view = selection.checklist(c.ctrl, "one")


@then("both preferences need my review and the baseline is active")
def nag(c):
    assert c.view["needs_review"] == ["annotations", "formatter"]
    assert all(
        p["chosen"] is None and not p["active"] for p in c.view["choices"].values()
    )


@given("I choose both optional features off")
@when("I choose both optional features off")
def keep_off(c):
    c.initial = c.select(OFF)


@then("the checklist records both off and the exact matrix passes")
def explicit(c):
    assert (
        c.initial["needs_review"] == [] and c.initial["request"]["status"] == "active"
    )
    assert all(p["chosen"] is False for p in c.initial["choices"].values())
    assert c.initial["verified_receipt"]["evidence"]["observed"] == "a  b"


@when("I choose both optional features off again")
def repeat(c):
    c.replayed = c.select(OFF)


@then("the original evidence is reused without a second activation")
def cached(c):
    assert c.replayed == c.initial
    assert len((c.root / "runs").read_text().splitlines()) == 1
    with c.ctrl.db() as db:
        assert (
            db.execute(
                "SELECT COUNT(*) FROM event WHERE kind='feature-activated'"
            ).fetchone()[0]
            == 1
        )


@when("I request incompatible preferences")
def invalid(c):
    try:
        c.select({k: True for k in OFF})
    except ValueError as e:
        c.reason = str(e)
    else:
        raise AssertionError("conflicting choices accepted")


@then("the response explains two valid alternatives and preserves the active set")
def options(c):
    assert "Keep formatter off or keep annotations off" in c.reason
    assert selection.checklist(c.ctrl, "one") == c.initial


@when("the trusted checker blocks review of the enabled formatter")
def reject(c):
    (c.root / "reject").touch()
    c.blocked_selection = c.select(ON)


@then("my choice is saved, the reminder is cleared, and the baseline remains active")
def retained(c):
    view = c.blocked_selection
    assert view["needs_review"] == []
    assert (
        view["request"]["status"] == "blocked"
        and "workflow" in view["request"]["reason"]
    )
    assert (
        view["choices"]["formatter"]["chosen"]
        and not view["choices"]["formatter"]["active"]
    )
    assert view["verified_receipt"] is None


@given("a job has already started")
def first(c):
    c.ctrl.start("one", "earlier", "first", [])


@when("I enable the formatter and start another job")
def second(c):
    assert c.select(ON)["request"]["status"] == "active"
    c.ctrl.start("one", "later", "second", [])


@then("the original job retains its configuration and the new job sees the formatter")
def pinned(c):
    with c.ctrl.db() as db:
        assert (
            c.ctrl.job_effective(db, "one", "earlier", "plan")["features"]["formatter"]
            == "disabled"
        )
        assert (
            c.ctrl.job_effective(db, "one", "later", "plan")["features"]["formatter"]
            == "enabled"
        )
        assert c.ctrl.effective(db, "two")["features"]["formatter"] == "disabled"


@then("a formatter emergency stop applies to the new job immediately")
def kill(c):
    c.ctrl.switch("one", "formatter", True)
    with c.ctrl.db() as db:
        assert (
            c.ctrl.job_effective(db, "one", "later", "plan")["features"]["formatter"]
            == "stopped"
        )


@when("an unprivileged identity or a production request tries to enable the formatter")
def denied(c):
    for principal, env in [("guest", ENV), ("tester", "production")]:
        ctrl = Control(c.ctrl.config, c.ctrl.state, c.ctrl.repos, principal)
        try:
            selection.select(ctrl, "one", env, ON)
        except ValueError as err:
            assert "lacks" in str(err) or "environment" in str(err)
        else:
            raise AssertionError("outside scope")


@then("no review, test or activation has been recorded")
def none(c):
    assert selection.checklist(c.ctrl, "one")["request"] is None
    assert not (c.root / "runs").exists()


@when("the project commit changes and I retry the selection")
def advance(c):
    git(c.repo, "commit", "--allow-empty", "-m", "update")
    git(c.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    c.retried = selection.select(c.ctrl, "one", ENV)


@then("the new source is tested and recorded independently")
def fresh(c):
    assert c.initial["request"]["fingerprint"] != c.retried["request"]["fingerprint"]
    assert c.retried["request"]["status"] == "active"
    assert len((c.root / "runs").read_text().splitlines()) == 2


@when("a slow enabled request overlaps a later keep-off request")
def overlap(c):
    (c.root / "slow").touch()
    with ThreadPoolExecutor() as pool:
        first = pool.submit(c.select, ON)
        limit = time.monotonic() + 3
        while not (c.root / "started").exists():
            assert time.monotonic() < limit
            time.sleep(0.01)
        c.last = c.select(OFF)
        first.result(timeout=3)


@then("the final active selection is the latest saved one")
def wins(c):
    final = selection.checklist(c.ctrl, "one")
    assert final == c.last and not final["choices"]["formatter"]["active"]
    assert final["request"]["status"] == "active"


@given("an exact selection requires independent review")
def reviewed_gate(c):
    p = json.loads(c.policy.read_text())
    p["required_gates"].append("review")
    p["principals"]["tester"].append("feature-attest")
    c.policy.write_text(json.dumps(p))
    file = c.ctrl.config / "features.json"
    spec = json.loads(file.read_text())
    spec["features"]["review"] = {"default": True, "requires": []}
    file.write_text(json.dumps(spec))


@when("I enable the formatter with a checker that reports every gate passed")
def unsigned(c):
    c.view = c.select(ON)


@then(
    "the controller records the result and blocks activation for missing independent review"
)
def resists(c):
    assert c.view["request"]["status"] == "blocked"
    assert set(c.view["blocked_report"]["gates"].values()) == {"passed"}
    assert not c.view["choices"]["formatter"]["active"]
    try:
        selection.attest(c.ctrl, "one", ENV, c.view["request"]["fingerprint"])
    except ValueError as err:
        assert "distinct" in str(err)
    else:
        raise AssertionError("self approval accepted")


@when("an authorized separate reviewer approves that exact request")
def attest(c):
    other = Control(c.ctrl.config, c.ctrl.state, c.ctrl.repos, "reviewer")
    fp = c.view["request"]["fingerprint"]
    c.proof = selection.attest(other, "one", ENV, fp)


@then("a retry activates the tested selection without another checklist")
def verified(c):
    view = selection.select(c.ctrl, "one", ENV)
    assert view["choices"]["formatter"]["active"] and not view["needs_review"]
    assert view["verified_receipt"]["review"] == c.proof


@when("the source changes before another job dispatches")
def stale(c):
    git(c.repo, "commit", "--allow-empty", "-m", "new source")
    git(c.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    assert selection.checklist(c.ctrl, "one")["evidence_currency"] == "stale"
    c.ctrl.start("one", "next", "next change", [])


@then("dispatch automatically obtains fresh passing evidence")
def rerun(c):
    view = selection.checklist(c.ctrl, "one")
    assert view["active_evidence_currency"] == "current"
    assert view["active_fingerprint"] != c.initial["active_fingerprint"]
    assert len((c.root / "runs").read_text().splitlines()) == 2


@given(
    "the current revision has verified both an all-off and an enabled formatter selection"
)
def eligible(c):
    p = json.loads(c.policy.read_text())
    p["selection"]["recovery_compatibility"] = "stateless-v1"
    c.policy.write_text(json.dumps(p))
    c.initial = c.select(OFF)
    c.selected = c.select(ON)
    assert c.selected["choices"]["formatter"]["active"]


@when("a post-activation failure requests recovery")
def restore(c):
    c.view = selection.recover(c.ctrl, "one", ENV, "synthetic failed health check")


@then("the verified compatible all-off selection is restored with its original receipt")
def fallback(c):
    assert c.view["active_fingerprint"] == c.initial["active_fingerprint"]
    assert (
        not c.view["choices"]["formatter"]["active"]
        and c.view["request"]["status"] == "rolled_back"
    )


@then("the requested selection stays saved without a reminder")
def no_nag(c):
    assert not c.view["needs_review"] and c.view["choices"]["formatter"]["chosen"]
    assert "synthetic failed health" in c.view["request"]["reason"]


@given("the worktree contains a later commit outside the registered project branch")
def unrelated(c):
    c.registered = git(c.repo, "rev-parse", "refs/remotes/origin/main")
    git(c.repo, "switch", "-c", "unrelated")
    git(c.repo, "commit", "--allow-empty", "-m", "unrelated work")


@when("I enable the formatter and start a job from the registered branch")
def selected_branch(c):
    c.view = c.select(ON)
    c.job = c.ctrl.start("one", "scoped", "scoped", [])


@then("the receipt and the job both name the registered branch commit")
def same_branch(c):
    assert c.view["request"]["status"] == "active"
    with c.ctrl.db() as db:
        identity = json.loads(
            db.execute("SELECT identity FROM matrix_receipt").fetchone()[0]
        )
    assert (
        c.job["base"]
        == identity["revision"]
        == c.registered
        != git(c.repo, "rev-parse", "HEAD")
    )


@when("a formatter emergency stop arrives during a slow selection test")
def interrupt(c):
    (c.root / "slow").touch()
    with ThreadPoolExecutor() as pool:
        running = pool.submit(c.select, ON)
        limit = time.monotonic() + 3
        while not (c.root / "started").exists():
            assert time.monotonic() < limit
            time.sleep(0.01)
        start = time.monotonic()
        c.ctrl.switch("one", "formatter", True)
        c.view = running.result(timeout=3)
        c.time_to_stop = time.monotonic() - start


@then("the checker is interrupted within three seconds and its choice stays pending")
def interrupted(c):
    assert c.time_to_stop < 3
    assert c.view["request"]["status"] == "blocked"
    assert "interrupted" in c.view["request"]["reason"]
    assert (
        c.view["choices"]["formatter"]["chosen"]
        and not c.view["choices"]["formatter"]["active"]
    )
    assert not c.view["verified_receipt"]


@when("I read the feature history")
def history(c):
    c.history = selection.history(c.ctrl, "one")


@then("I see who selected the preferences, the environment, and the activated proof")
def history_result(c):
    request = c.history["requests"][0]
    event = c.history["events"][0]
    assert request["principal"] == "tester" and request["environment"] == "local-development"
    assert request["choices"] and not any(request["choices"].values())
    assert event["kind"] == "feature-activated" and event["at"]
    assert event["detail"] == request["fingerprint"]

@given("annotations is a stateful preference")
def stateful(c):
    path = c.ctrl.config / "features.json"
    catalog = json.loads(path.read_text())
    catalog["features"]["annotations"]["stateful"] = True
    path.write_text(json.dumps(catalog))
    path = c.ctrl.config.parent / "pilot" / "validate.py"
    script = path.read_text().split("print(json.dumps", 1)[0]
    path.write_text(
        script
        + """
import hashlib, sqlite3
from contextlib import closing
def measure(value):
    return hashlib.sha256(value.encode()).hexdigest()
database = Path('sample.db')
trail = []
for i, enabled in enumerate((False, True, False, True)):
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute('CREATE TABLE IF NOT EXISTS notes(k PRIMARY KEY,v)')
        if i == 0: conn.execute("INSERT INTO notes VALUES('body','draft')")
        if i == 1: conn.execute("INSERT INTO notes VALUES('annotation','remember me')")
        if i == 2: conn.execute("UPDATE notes SET v='edited while disabled' WHERE k='body'")
        if i == 3 and (data/'lose-edit').exists():
            conn.execute("UPDATE notes SET v='lost' WHERE k='annotation'")
        observed = dict(conn.execute("SELECT k,v FROM notes"))
        entry = {'enabled':enabled, 'store':str(database.stat().st_ino),
                 'baseline_sha256':measure(observed['body'])}
        if enabled: entry['feature_sha256'] = measure(observed['annotation'])
        trail.append(entry)
print(json.dumps({'fingerprint':r['fingerprint'],'gates':g,'evidence':{'state-cycle:annotations':trail}}))
"""
    )
    policy = json.loads(c.policy.read_text())
    policy["selection"]["driver_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    c.policy.write_text(json.dumps(policy))


@when("the checker edits one durable store through off, on, off and on")
def cycle(c):
    c.view = c.select({**OFF, "annotations": True})


@then("the selection receipt proves both baseline and optional edits survived")
def both_edits(c):
    assert c.view["request"]["status"] == "active", c.view
    evidence = c.view["verified_receipt"]
    assert evidence["gates"]["state-cycle:annotations"] == "passed"
    trail = evidence["evidence"]["state-cycle:annotations"]
    assert (
        trail[-1]["baseline_sha256"]
        == hashlib.sha256(b"edited while disabled").hexdigest()
    )
    assert trail[-1]["feature_sha256"] == hashlib.sha256(b"remember me").hexdigest()


@when("the driver loses an optional edit during the final enable")
def loses_edit(c):
    (c.root / "lose-edit").touch()
    c.view = c.select(OFF)


@then("the reported pass is rejected and no selection becomes active")
def lost(c):
    assert c.view["request"]["status"] == "blocked"
    assert c.view["active_fingerprint"] is None
    assert "did not preserve" in c.view["request"]["reason"]
