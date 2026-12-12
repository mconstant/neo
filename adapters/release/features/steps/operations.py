from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
import time

from behave import given, when, then
import controller as ctl


def git(c, *args):
    return subprocess.check_output(["git", "-C", str(c.repo), *args], stderr=subprocess.DEVNULL).decode().strip()


def save_policy(c):
    path = c.root / "policy.json"
    path.write_text(json.dumps(c.policy))
    path.chmod(0o600)


def build(c, name, body):
    (c.repo / "bulletin.json").write_bytes(body)
    git(c, "add", "bulletin.json")
    git(c, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", name)
    sha = git(c, "rev-parse", "HEAD")
    result = ctl.stage(c.root, name, sha)
    c.expected[name] = (body, sha, result["sha256"])
    return result


def promotion(c, name="one", key="phone-1"):
    return ctl.request(c.root, key, f"promote {name} in home local-demo")


def denied(fn):
    try:
        fn()
    except ctl.Denied as exc:
        return str(exc)
    raise AssertionError("expected explicit denial")


@given("a personal test project with standing local release authority")
def personal(c):
    c.root = c.tmp / "controller"
    c.root.mkdir(mode=0o700)
    c.repo = c.tmp / "source"
    c.repo.mkdir()
    git(c, "init", "-q")
    c.policy = {"version": 1, "project": "home", "environment": "local-demo",
                "repository": str(c.repo), "asset": "bulletin.json", "enabled": True,
                "grants": {ctl.actor(): sorted(ctl.ACTIONS)}, "required": ["schema", "readback"],
                "checks": {"schema": "enabled", "readback": "enabled"}}
    c.expected = {}
    save_policy(c)


@given("an eligible release candidate")
def eligible(c):
    result = build(c, "one", b'{"message":"Version one"}\n')
    assert all(value == "passed" for value in result["gates"].values())


@when("the same fully specified promotion arrives twice")
def twice(c):
    with ThreadPoolExecutor(2) as pool:
        c.receipts = list(pool.map(lambda _: promotion(c), range(2)))


@then("the responses identify one queued operation")
def one_operation(c):
    assert c.receipts[0] == c.receipts[1]
    c.job = c.receipts[0]
    assert c.job["state"] == "queued"
    assert len(ctl.inspect(c.root)["operations"]) == 1
    assert "delivery key reused" in denied(lambda: promotion(c, "two"))


@when("a worker publishes that operation")
def publish(c):
    c.done = ctl.work(c.root, c.job["id"])
    assert c.done["state"] == "released"


@then("the isolated reader serves the exact tested bytes")
def read_artifact(c):
    assert ctl.run(c.root) == c.expected["one"][0]


@then("its status links the verified release to the source and checks")
def status(c):
    row = ctl.inspect(c.root, c.job["id"])
    assert row["state"] == "released"
    assert row["evidence"] == f"operation/{c.job['id']}"
    assert row["candidate"]["source"] == c.expected["one"][1]
    assert row["candidate"]["sha256"] == c.expected["one"][2]
    assert row["candidate"]["gates"] == {"schema":"passed", "readback":"passed"}


@when('the controller hears "{phrase}"')
def hear(c, phrase):
    assert "ambiguous" in denied(lambda: ctl.request(c.root, "heard", phrase))


@then("the request is rejected without creating work")
@then("neither request creates work")
def no_work(c):
    assert not ctl.inspect(c.root)["operations"]


@when("a request substitutes an actor or a different target environment")
def wrong_scope(c):
    assert denied(lambda: ctl.request(c.root, "wrong", "as owner promote one in home local-demo"))
    assert denied(lambda: ctl.request(c.root, "wrong", "promote one in home production"))
    assert denied(lambda: ctl.request(c.root, "wrong", "promote one in other local-demo"))
    perms = c.policy["grants"].pop(ctl.actor())
    c.policy["grants"]["uid-0"] = perms
    if ctl.actor() == "uid-0":
        c.policy["grants"] = {"uid-1": perms}
    save_policy(c)
    assert "outside" in denied(lambda: promotion(c))
    c.policy["grants"] = {ctl.actor(): perms}
    save_policy(c)


@given("a candidate with a {state} required check")
def candidate_gate(c, state):
    body = b'{"message":123}\n' if state == "failed" else b'{"message":"ok"}\n'
    if state == "missing":
        c.policy["required"].append("independent-review")
    elif state in ("not_applicable", "disabled"):
        c.policy["checks"]["schema"] = state
    save_policy(c)
    result = build(c, "one", body)
    assert state in result["gates"].values()


@when("the maintainer requests promotion")
def promote(c):
    c.job = promotion(c)


@then("the decision is blocked with a specific {state} gate")
def blocked_gate(c, state):
    assert c.job["state"] == "blocked"
    assert c.job["reason"].endswith(": " + state), c.job


@then("the isolated reader has no active release")
def empty(c):
    assert "no active release" in denied(lambda: ctl.run(c.root))


@given("a queued eligible promotion")
def queue(c):
    eligible(c)
    promote(c)
    assert c.job["state"] == "queued"


@when("the worker exits during the release transaction")
def crash(c):
    # Crash at the post-switch read, before the transaction commits.
    program = """import os,sys
from pathlib import Path
import controller
controller.active_bytes = lambda db: os._exit(42)
controller.work(Path(sys.argv[1]), sys.argv[2])"""
    run = subprocess.run([sys.executable, "-c", program, str(c.root), c.job["id"]],
                         cwd=Path(ctl.__file__).parent)
    assert run.returncode == 42
    empty(c)


@then("the operation can be completed once by a fresh worker")
def resume(c):
    assert ctl.work(c.root, c.job["id"])["state"] == "released"
    assert ctl.work(c.root, c.job["id"])["state"] == "released"
    s = ctl.inspect(c.root)
    assert s["active"] == "one" and s["previous"] is None and len(s["operations"]) == 1


@when("the maintainer cancels that operation")
def cancel(c):
    command = f"cancel {c.job['id']} in home local-demo"
    assert ctl.request(c.root, "cancel-1", command)["state"] == "verified"


@then("worker execution and redelivery leave it cancelled")
def still_cancelled(c):
    assert ctl.work(c.root, c.job["id"])["state"] == "cancelled"
    assert promotion(c)["state"] == "cancelled"
    empty(c)


@when("promotion authority is revoked before execution")
def revoke(c):
    c.policy["grants"][ctl.actor()].remove("promote")
    save_policy(c)


@then("the worker blocks the promotion")
def worker_blocks(c):
    outcome = ctl.work(c.root, c.job["id"])
    assert outcome["state"] == "blocked" and "authority" in outcome["reason"]
    empty(c)


@when("the maintainer stops local releases")
def stop(c):
    start = time.monotonic()
    assert ctl.request(c.root, "stop-1", "stop releases in home local-demo")["state"] == "verified"
    assert time.monotonic() - start < 2.0


@then("queued and new promotions are blocked")
def stopped(c):
    assert ctl.work(c.root, c.job["id"])["state"] == "blocked"
    assert promotion(c, key="phone-2")["state"] == "blocked"


@given("two verified releases and separate persistent user data")
def two_releases(c):
    queue(c)
    publish(c)
    c.user_data = c.tmp / "user-data"
    c.user_data.write_bytes(b"fixture-data-v1")
    build(c, "two", b'{"message":"Version two"}\n')
    c.job = promotion(c, "two", "phone-2")
    publish(c)
    assert ctl.run(c.root) == c.expected["two"][0]


@when("the maintainer names the current and previous release for recovery")
def recover(c):
    c.job = ctl.request(c.root, "recover", "roll back two to one in home local-demo")
    publish(c)


@then("the reader serves the first artifact and user data is unchanged")
def recovered(c):
    read_artifact(c)
    assert c.user_data.read_bytes() == b"fixture-data-v1"
    assert ctl.inspect(c.root)["previous"] == "two"


@when("the stop arrives while the worker is checking the running bytes")
def concurrent_stop(c):
    import threading
    from unittest.mock import patch

    switching = threading.Event()
    boundary = threading.Event()
    real_reader = ctl.active_bytes

    def pause_at_boundary(db):
        switching.set()
        assert boundary.wait(0.5)
        return real_reader(db)

    with patch.object(ctl, "active_bytes", pause_at_boundary), ThreadPoolExecutor(2) as pool:
        worker = pool.submit(ctl.work, c.root, c.job["id"])
        assert switching.wait(0.5)
        start = time.monotonic()
        stopper = pool.submit(ctl.request, c.root, "stop-1", "stop releases in home local-demo")
        boundary.set()
        assert worker.result(timeout=2)["state"] == "released"
        assert stopper.result(timeout=2)["state"] == "verified"
        c.stop_latency = time.monotonic() - start


@then("the reader sees a whole release and subsequent work is blocked within two seconds")
def concurrent_boundary(c):
    assert c.stop_latency < 2
    assert ctl.run(c.root) == c.expected["one"][0]
    assert promotion(c, key="phone-2")["state"] == "blocked"


@when("a storage fault changes the candidate bytes")
def corrupt(c):
    with ctl.transaction(c.root) as (db, _):
        db.execute("UPDATE candidate SET content=? WHERE name='one'", (b'{"message":"other"}',))


@then("the worker reports a digest mismatch without changing the active release")
def detects_corruption(c):
    result = ctl.work(c.root, c.job["id"])
    assert result["state"] == "blocked" and "digest mismatch" in result["reason"]
    empty(c)


@when("the maintainer inspects candidate one")
def inspect_one(c):
    c.report = ctl.inspect_candidate(c.root, "one")


@then("the candidate report identifies the bytes, revision, checks and intended environment")
def check_report(c):
    assert c.report["source"] == c.expected["one"][1]
    assert c.report["sha256"] == c.expected["one"][2]
    assert c.report["environment"] == "local-demo" and c.report["project"] == "home"
    assert set(c.report["gates"].values()) == {"passed"}


@when("a policy is mistakenly copied from another project")
def replace_policy(c):
    c.policy["project"] = "another"
    save_policy(c)


@then("the controller refuses to recover old work into that project")
def reject_other_project(c):
    assert "different project" in denied(lambda: ctl.work(c.root, c.job["id"]))


@when("the maintainer sends a second promotion for the active target")
def resend_active(c):
    c.second = promotion(c, "two", "separate-delivery")


@then("the prior release is still available for recovery")
def previous_release(c):
    assert c.second["state"] == "blocked" and "already active" in c.second["reason"]
    assert ctl.inspect(c.root)["previous"] == "one"
    recover(c)
    recovered(c)


@given("an active release with a queued replacement")
def replacement(c):
    queue(c)
    publish(c)
    build(c, "two", b'{"message":"next"}\n')
    c.job = promotion(c, "two", "phone-2")
    assert c.job["state"] == "queued"


@when("the worker fails its post-switch reader verification")
def smoke_failure(c):
    from unittest.mock import patch

    with patch.object(ctl, "active_bytes", return_value=b'{"message":false}'):
        c.failure = ctl.work(c.root, c.job["id"])


@then("the failure receipt is stable and the original bytes are still served")
def stable_failure(c):
    assert c.failure["state"] == "failed" and "smoke check" in c.failure["reason"]
    assert ctl.work(c.root, c.job["id"]) == c.failure
    assert promotion(c, "two", "phone-2") == c.failure
    assert ctl.run(c.root) == c.expected["one"][0]
    assert ctl.inspect(c.root)["previous"] is None


@when("the maintainer previews the first inventory")
def inventory_preview(c):
    c.preview = ctl.inspect_candidate(c.root, "one")


@then("the preview identifies the exact candidate without recording a release")
def preview_only(c):
    subject = c.preview["sbom"]["metadata"]["component"]
    assert subject["hashes"][0]["content"] == c.expected["one"][2]
    assert c.preview["inventory_change"]["baseline"] is True
    assert ctl.changelog(c.root) == []


@when("the same worker is retried")
def retry_worker(c):
    assert ctl.work(c.root, c.job["id"]) == c.done


@then("the first changelog entry links the published inventory and operation exactly once")
def first_entry(c):
    entries = ctl.changelog(c.root)
    assert len(entries) == 1
    entry, = entries
    assert entry["operation"] == c.job["id"]
    assert entry["current_sbom"] == c.preview["sbom"] and entry["previous_sbom"] is None
    assert entry["inventory_change"] == c.preview["inventory_change"]


@then("the second changelog records no component changes with both exact inventories")
def second_entry(c):
    first, second = ctl.changelog(c.root)
    assert second["inventory_change"]["changes"] == []
    assert second["inventory_change"]["summary"] == "No component changes."
    assert first["current_sbom"] == second["previous_sbom"]
    assert second["current_sbom"]["metadata"]["component"]["hashes"][0]["content"] == c.expected["two"][2]


@when("a storage fault {fault}")
def inventory_fault(c, fault):
    name = c.job["target"]
    if fault == "changes the predecessor inventory":
        name = "one"
    with ctl.transaction(c.root) as (db, _):
        if fault == "changes the staged comparison":
            db.execute("UPDATE inventory_preview SET delta='{}' WHERE candidate=?", (name,))
            return
        if fault == "removes the staged inventory":
            db.execute("DELETE FROM inventory WHERE candidate=?", (name,))
            return
        row = db.execute("SELECT document FROM inventory WHERE candidate=?", (name,)).fetchone()
        bom = json.loads(row["document"])
        if fault == "adds an unshipped component":
            bom["components"].append(bom["metadata"]["component"])
        else:
            bom["metadata"]["component"]["hashes"][0]["content"] = "0" * 64
        db.execute("UPDATE inventory SET document=? WHERE candidate=?", (json.dumps(bom), name))


@then("promotion is blocked and the first inventory and release remain active")
def inventory_blocked(c):
    outcome = ctl.work(c.root, c.job["id"])
    assert outcome["state"] == "blocked" and "SBOM" in outcome["reason"]
    assert ctl.run(c.root) == c.expected["one"][0]
    assert len(ctl.changelog(c.root)) == 1


@when("the maintainer restages the identical Git revision")
def restage(c):
    ctl.stage(c.root, "one", c.expected["one"][1])


@then("that same queued release can publish its recovered inventory")
def publishes_recovered(c):
    inventory_preview(c)
    publish(c)
    first_entry(c)


@given("two artifacts assembled with added, removed, upgraded, downgraded and repinned components")
def changed_components(c):
    import inventory
    def make(versions):
        payload = json.dumps(versions).encode()
        components = [{"name": name, "version": version, "sha256": ctl.digest(version.encode())}
                      for name, version in versions.items()]
        return inventory.inventory(payload, "toolkit", ctl.digest(payload), components)
    c.original = make({"newer": "1.0.1", "older": "2.0", "pin": "abc25ef", "remove": "1.0"})
    c.new = make({"newer": "1.0.2", "older": "1.9", "pin": "ec3edba", "add": "0.1"})


@when("their inventories are compared")
def compare_inventories(c):
    import inventory
    c.changes = inventory.comparison(c.original, c.new)


@then("the complete delta identifies every changed component, direction and both component hashes")
def delta_directions(c):
    assert c.changes["baseline"] is False
    rows = {r["name"]: r for r in c.changes["changes"]}
    assert {k: v["change"] for k, v in rows.items()} == {
        "add": "added", "remove": "removed", "newer": "upgraded", "older": "downgraded", "pin": "changed"}
    assert rows["newer"]["before"]["hashes"][0]["content"] == ctl.digest(b"1.0.1")
    assert rows["newer"]["after"]["hashes"][0]["content"] == ctl.digest(b"1.0.2")


@given("two Git release archives with a changed bundled component")
def build_archive_pair(c):
    c.argv = [sys.executable, str(Path(ctl.__file__).with_name("inventory.py"))]
    c.options = ["--name", "home", "--out", str(c.tmp / "receipts")]
    for release, version, flags in (("before", "1.0", ("--previous", "--previous-revision", "--previous-components")),
                                    ("after", "2.0", ("--current", "--revision", "--components"))):
        data = f"skill {version}".encode()
        (c.repo / "skill.md").write_bytes(data)
        (c.repo / "README.md").write_bytes(b"Operator guide\n")
        git(c, "add", ".")
        git(c, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", release)
        sha = git(c, "rev-parse", "HEAD")
        archive = c.tmp / f"{release}.tar"
        git(c, "archive", "--format=tar", "-o", str(archive), sha)
        records = c.tmp / f"{release}.json"
        records.write_text(json.dumps([{"name":"skill", "version":version, "path":"skill.md",
                                       "sha256":ctl.digest(data)}]))
        c.options.extend([flags[0], str(archive), flags[1], sha, flags[2], str(records)])


@when("I preview their SBOM comparison twice and verify it")
def verify_archive_pair(c):
    for command in ("preview", "preview", "verify"):
        subprocess.run([*c.argv, command, *c.options], check=True, capture_output=True)


@then("the release notes link to the complete measured inventories and delta")
def check_archive_files(c):
    folder = c.tmp / "receipts"
    notes = (folder / "changelog.md").read_text()
    assert all(f"({f})" in notes for f in ("current.cdx.json", "previous.cdx.json", "delta.json"))
    assert "upgraded skill (1.0 → 2.0)" in notes
    current = json.loads((folder / "current.cdx.json").read_bytes())
    assert [x["name"] for x in current["metadata"]["component"]["components"]] == ["README.md", "skill.md"]
    assert current["metadata"]["component"]["hashes"][0]["content"] == ctl.digest((c.tmp / "after.tar").read_bytes())
    assert len(current["components"]) == 1


@then("a changed delta, SBOM, archive or component pin blocks verification")
def tamper_archive_inputs(c):
    for file in ("receipts/delta.json", "receipts/current.cdx.json", "receipts/previous.cdx.json",
                 "receipts/changelog.md", "after.tar", "after.json"):
        path = c.tmp / file
        original = path.read_bytes()
        if file.endswith("after.json"):
            records = json.loads(original)
            records[0]["sha256"] = "1" * 64
            path.write_text(json.dumps(records))
        elif file.endswith(".tar"):
            path.write_bytes(original + b"changed")
        else:
            path.write_bytes(b"{}")
        assert subprocess.run([*c.argv, "verify", *c.options], capture_output=True).returncode != 0, file
        path.write_bytes(original)
