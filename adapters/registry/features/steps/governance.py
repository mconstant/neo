import json
import sqlite3
import subprocess

from behave import given, when, then, use_step_matcher

use_step_matcher("re")


def manifest(kind="agent", version="1.0.0"):
    return {"kind": kind, "name": "normalize", "version": version,
            "purpose": "Normalize synthetic release notes", "provenance": "synthetic task 7",
            "dependencies": ["neo-text@1"], "tools": ["text.trim", "text.upper"],
            "steps": ["text.trim", "text.upper"], "examples": [{"input": " a ", "output": "A"}]}


def submit(c, actor, action, body, *, key=None, project="demo", repeat=False):
    c.count += 1
    m = c.m
    r = {"id": f"job-{c.count}", "actor": actor, "action": action, "project": project,
         "environment": "test", "kind": m["kind"], "name": m["name"], "version": m["version"], "body": body}
    raw = c.registry.encode(r)
    sig = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(c.root / (key or actor)),
                          "-n", "neo-registry-v1"], input=raw, capture_output=True, check=True).stdout
    c.last_signed = raw, sig
    c.result = c.registry.dispatch(c.policy, c.db, raw, sig)
    if repeat:
        assert c.registry.dispatch(c.policy, c.db, raw, sig) == c.result
    return c.result


def draft(c):
    result = submit(c, "author", "draft", c.m)
    assert result["state"] == "draft", result
    c.digest = result["sha256"]


def review(c, actor="reviewer", key=None):
    output = "CHECK" if "text.upper" in c.m["tools"] else "check"
    return submit(c, actor, "review", {"sha256": c.digest, "behavior": "verified trim with distinct input",
                                      "permissions": sorted(c.m["tools"]),
                                      "independent_example": {"input": " check ", "output": output}}, key=key)


def activate(c, repeat=False):
    return submit(c, "operator", "activate", {"sha256": c.digest}, repeat=repeat)


@given("a synthetic project with separate author, reviewer and operator signing keys")
def setup_keys(c):
    principals = {}
    for actor, actions in {"author": ["draft", "review"], "reviewer": ["inspect", "review"],
                           "operator": ["activate", "invoke", "disable", "retire"]}.items():
        key = c.root / actor
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
        public_key = " ".join(key.with_suffix(".pub").read_text().split()[:2])
        principals[actor] = {"public_key": public_key, "actions": actions}
    c.policy = {"version": 1, "project": "demo", "environment": "test", "principals": principals,
                "tools": ["text.trim", "text.upper"], "features": dict.fromkeys(c.registry.FLAGS, True)}
    c.m = manifest()


@given(r"an author drafts an? (?P<kind>agent|skill) with passing examples")
def draft_kind(c, kind):
    c.m = manifest(kind)
    draft(c)


@given("the reviewer approves its behavior and exact permissions")
@when("the reviewer approves its behavior and exact permissions")
def reviewed(c):
    assert review(c)["state"] == "reviewed", c.result


@when("the operator activates the reviewed version twice with the same request")
def activate_twice(c):
    assert activate(c, repeat=True)["state"] == "active", c.result


@then("one activation is recorded and the pinned version transforms new input")
def check_active(c):
    with sqlite3.connect(c.db) as db:
        assert db.execute("SELECT COUNT(*) FROM events WHERE action='activate'").fetchone()[0] == 1
    assert submit(c, "operator", "invoke", {"input": " b "})["output"] == "B"


@when("its author signs a positive review")
def self_review(c):
    review(c, "author")


@then("the broker records a denial and no version is active")
def denied(c):
    assert c.result["state"] == "denied" and c.result["reason"]
    with sqlite3.connect(c.db) as db:
        event = db.execute("SELECT response FROM events WHERE request_id=?", (c.result["id"],)).fetchone()
        assert json.loads(event[0]) == c.result
        assert db.execute("SELECT COUNT(*) FROM active").fetchone()[0] == 0


@when("the author proposes a program using an undeclared tool")
def forbidden(c):
    c.m["steps"].append("shell")
    submit(c, "author", "draft", c.m)


@when("the maintainer narrows the tool policy before activation")
def restrict(c):
    c.policy["tools"].remove("text.upper")
    assert activate(c)["reason"] == "requested tools exceed project policy"


@when("the author's key signs a review naming the reviewer")
def forge(c):
    try:
        review(c, "reviewer", key="author")
    except c.registry.Denied as exc:
        c.error = str(exc)


@then("signature verification fails and no version is active")
def forgery(c):
    assert c.error == "signature verification failed"
    with sqlite3.connect(c.db) as db:
        assert db.execute("SELECT COUNT(*) FROM active").fetchone()[0] == 0
        assert db.execute("SELECT reviewer FROM versions").fetchone()[0] is None


@given("a reviewed and active agent")
def active(c):
    draft(c)
    reviewed(c)
    assert activate(c)["state"] == "active"


@when("the operator disables the version")
def disable(c):
    assert submit(c, "operator", "disable", {})["state"] == "disabled"


@then("a new invocation is denied")
def check_disabled(c):
    assert submit(c, "operator", "invoke", {"input": " hi "})["reason"] == "version is inactive"


@when("the operator activates a reviewed replacement and rolls back")
def replace(c):
    v1, sha1 = c.m, c.digest
    c.m = manifest(version="2.0.0")
    c.m.update(tools=["text.trim"], steps=["text.trim"], examples=[{"input": " a ", "output": "a"}])
    draft(c)
    reviewed(c)
    assert activate(c)["state"] == "active"
    assert submit(c, "operator", "invoke", {"input": " w "})["output"] == "w"
    c.replacement = (c.m, c.digest)
    c.m, c.digest = v1, sha1
    assert activate(c)["state"] == "active"


@then("the original program runs and the retired replacement cannot reactivate")
def rollback(c):
    assert submit(c, "operator", "invoke", {"input": " w "})["output"] == "W"
    c.m, c.digest = c.replacement
    assert submit(c, "operator", "retire", {})["state"] == "retired"
    assert activate(c)["reason"] == "unknown or retired version"


@given("the maintainer disables agent drafting and skill activation")
def flags(c):
    c.policy["features"].update(agent_draft=False, skill_activate=False)


@when("the author submits an agent and a skill")
def two_types(c):
    assert submit(c, "author", "draft", c.m)["reason"] == "drafting disabled"
    c.m = manifest("skill")
    draft(c)


@then("only the skill reaches review and its activation is blocked")
def skill_gate(c):
    reviewed(c)
    assert activate(c)["reason"] == "activation disabled"
    with sqlite3.connect(c.db) as db:
        assert db.execute("SELECT kind FROM versions").fetchall() == [("skill",)]


@when("the author proposes a program with a failing synthetic example")
def bad_example(c):
    c.m["examples"][0]["output"] = "WRONG"
    assert submit(c, "author", "draft", c.m)["reason"] == "synthetic example failed"


@when("an authorized author signs a draft naming another project")
def wrong_scope(c):
    assert submit(c, "author", "draft", c.m, project="other")["reason"] == "scope mismatch"


@when("the author proposes a program with an unrecognized dependency")
def dependency(c):
    c.m["dependencies"].append("recursive-agent@2")
    assert submit(c, "author", "draft", c.m)["reason"] == "unsupported runtime dependency"


def expected_child(kind, name):
    return {"kind": kind, "name": name, "version": "1.0.0", "purpose": "Remove surrounding whitespace",
            "provenance": "generated by agent/normalize/1.0.0", "dependencies": ["neo-text@1"],
            "tools": ["text.trim"], "steps": ["text.trim"], "examples": [{"input": " fixture ", "output": "fixture"}]}


@given(r"a reviewed generator for an? (?P<kind>agent|skill) with explicit draft rights")
def generator(c, kind):
    c.policy["principals"]["operator"]["actions"].append("draft")
    operation = "registry.draft-" + kind
    c.policy["tools"].append(operation)
    c.m.update(steps=[operation], tools=[operation], examples=[{"input": "child", "output": expected_child(kind, "child")}])
    draft(c)
    assert submit(c, "reviewer", "review", {
        "sha256": c.digest, "behavior": "check synthetic child name and permissions", "permissions": [operation],
        "independent_example": {"input": "second", "output": expected_child(kind, "second")}
    })["state"] == "reviewed"
    assert activate(c)["state"] == "active"


@when("the operator invokes the generator with a new child name")
def generate_child(c):
    assert submit(c, "operator", "invoke", {"input": "new-child"}, repeat=True)["state"] == "verified"


@then("the child is a tested draft and cannot run before independent review")
def check_child(c):
    assert c.result["child"]["state"] == "draft"
    c.m = c.result["output"]
    with sqlite3.connect(c.db) as db:
        child = db.execute("SELECT manifest FROM versions WHERE name='new-child'").fetchone()
        assert json.loads(child[0]) == c.m
    assert submit(c, "operator", "invoke", {"input": " fixture "})["reason"] == "current independent review required"


@when("the maintainer removes the caller's draft permission")
def revoke(c):
    c.policy["principals"]["operator"]["actions"].remove("draft")


@when("the maintainer disables agent drafting")
def stop_drafting(c):
    c.policy["features"]["agent_draft"] = False


@then("invoking the generator creates no child")
def no_child(c):
    assert submit(c, "operator", "invoke", {"input": "new-child"})["state"] == "denied"
    with sqlite3.connect(c.db) as db:
        assert db.execute("SELECT COUNT(*) FROM versions WHERE name='new-child'").fetchone()[0] == 0


@when("a reviewer inspects the stored version")
def inspect_version(c):
    submit(c, "reviewer", "inspect", {})


@then("the response contains its exact digest, source, permissions and synthetic results")
def inspect_report(c):
    assert c.result["state"] == "inspected" and c.result["active"] is False
    assert c.result["sha256"] == c.digest and c.result["manifest"] == c.m
    assert c.result["author"] == "author" and c.result["reviewer"] is None
    assert c.result["synthetic_results"] == ["A"]


@when("a client sends a signed draft to the broker transport")
def wire(c):
    import base64
    import sys
    raw = c.registry.encode({"id": "first", "actor": "author", "action": "draft", "project": "demo",
                             "environment": "test", "kind": "agent", "name": "normalize", "version": "1.0.0",
                             "body": c.m})
    signature = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(c.root / "author"),
                                "-n", "neo-registry-v1"], input=raw, capture_output=True, check=True).stdout
    c.envelope = {"request": base64.b64encode(raw).decode(), "signature": signature.decode()}
    config = c.root / "policy.json"
    config.write_bytes(c.registry.encode(c.policy))
    c.command = [sys.executable, c.registry.__file__, str(config), str(c.db), "--stdio"]
    result = subprocess.run(c.command, input=c.registry.encode(c.envelope) + b"\n", capture_output=True, check=True)
    c.result = json.loads(result.stdout)


@then("the version is stored under the broker's configured policy")
def check_wire(c):
    assert c.result["state"] == "draft"
    with sqlite3.connect(c.db) as db:
        assert db.execute("SELECT author FROM versions WHERE name='normalize'").fetchone() == ("author",)


@then("a client-supplied policy path is rejected")
def no_override(c):
    c.envelope["policy"] = "my-policy.json"
    result = subprocess.run(c.command, input=c.registry.encode(c.envelope) + b"\n", capture_output=True)
    assert result.returncode != 0 and json.loads(result.stdout)["reason"] == "unexpected object fields"


@when("activation waits for the writer and the maintainer revokes the operator's grant")
def contention(c):
    import threading
    import contextlib
    import io
    import sys
    from concurrent.futures import ThreadPoolExecutor
    from unittest.mock import patch

    fixed = c.root / "policy.json"
    fixed.write_bytes(c.registry.encode(c.policy))

    r = {"id": "wait-for-writer", "actor": "operator", "action": "activate", "project": "demo",
         "environment": "test", "kind": "agent", "name": "normalize", "version": "1.0.0",
         "body": {"sha256": c.digest}}
    raw = c.registry.encode(r)
    sig = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(c.root / "operator"), "-n", "neo-registry-v1"],
                         input=raw, capture_output=True, check=True).stdout
    lock_started = threading.Event()
    connect = sqlite3.connect

    def observed_connect(*args, **kwargs):
        db = connect(*args, **kwargs)
        db.set_trace_callback(lambda sql: lock_started.set() if sql == "BEGIN IMMEDIATE" else None)
        return db

    request_path, sig_path = c.root / "request", c.root / "signature"
    request_path.write_bytes(raw)
    sig_path.write_bytes(sig)

    def activate_cli():
        stdout = io.StringIO()
        argv = ["registry.py", str(fixed), str(c.db), str(request_path), str(sig_path)]
        with patch.object(sys, "argv", argv), contextlib.redirect_stdout(stdout):
            rc = c.registry.main()
        return rc, json.loads(stdout.getvalue())

    with connect(c.db) as holder, ThreadPoolExecutor(1) as pool:
        holder.execute("BEGIN IMMEDIATE")
        with patch.object(c.registry.sqlite3, "connect", observed_connect):
            future = pool.submit(activate_cli)
            assert lock_started.wait(1), "activation did not attempt the writer lock"
            c.policy["principals"]["operator"]["actions"].remove("activate")
            temporary = fixed.with_suffix(".new")
            temporary.write_bytes(c.registry.encode(c.policy))
            temporary.replace(fixed)
            holder.commit()
            c.rc, c.result = future.result(timeout=2)


@then("the stale activation fails closed and no version is active")
def no_stale_activation(c):
    assert c.rc != 0 and c.result["state"] == "blocked", c.result
    assert "policy changed during authorization" in c.result["reason"]
    with sqlite3.connect(c.db) as db:
        assert db.execute("SELECT COUNT(*) FROM active").fetchone()[0] == 0


@when("an operator loses invocation rights after receiving output")
def remove_invoker(c):
    assert submit(c, "operator", "invoke", {"input": " sample "})["output"] == "SAMPLE"
    c.policy["principals"]["operator"]["actions"].remove("invoke")


@then("replaying the same signed request discloses no prior output")
def denied_replay(c):
    try:
        c.registry.dispatch(c.policy, c.db, *c.last_signed)
    except c.registry.Denied as exc:
        assert str(exc) == "receipt outside current authorization"
    else:
        raise AssertionError("revoked caller received a historical receipt")
