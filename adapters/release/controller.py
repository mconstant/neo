#!/usr/bin/env python3
"""POSIX single-maintainer controller for a local JSON bulletin release target."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
import uuid

from inventory import comparison, inventory

SLUG = r"[a-z0-9][a-z0-9-]{0,63}"
SHA = r"(?:[0-9a-f]{40}|[0-9a-f]{64})"
LIMIT = 65536
GATES = ("schema", "readback")
ACTIONS = {"inspect", "stage", "promote", "rollback", "cancel", "stop", "work"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS scope (
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), project TEXT, environment TEXT, repository TEXT, asset TEXT);
CREATE TABLE IF NOT EXISTS candidate (
 name TEXT PRIMARY KEY, source TEXT, digest TEXT, config TEXT, gates TEXT, content BLOB);
CREATE TABLE IF NOT EXISTS inventory (
 candidate TEXT PRIMARY KEY, document TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS inventory_preview (
 candidate TEXT, predecessor TEXT, delta TEXT NOT NULL, PRIMARY KEY(candidate,predecessor));
CREATE TABLE IF NOT EXISTS release_entry (
 candidate TEXT PRIMARY KEY, operation TEXT UNIQUE NOT NULL, entry TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS operation (
 id TEXT PRIMARY KEY, actor TEXT, request_key TEXT, phrase TEXT, action TEXT,
 target TEXT, previous TEXT, state TEXT, reason TEXT, UNIQUE(actor,request_key));
CREATE INDEX IF NOT EXISTS by_state ON operation(state);
CREATE TABLE IF NOT EXISTS instance (
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), active TEXT, previous TEXT, stopped INTEGER);
INSERT OR IGNORE INTO instance VALUES(1,NULL,NULL,0);
"""


class Denied(ValueError):
    pass


def digest(data):
    return hashlib.sha256(data).hexdigest()


def private(path, kind):
    info = path.lstat()
    if not kind(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise Denied(f"{path.name} must be private and owned by the authenticated OS user")


def policy(root):
    private(root, stat.S_ISDIR)
    source = root / "policy.json"
    private(source, stat.S_ISREG)
    p = json.loads(source.read_bytes())
    if (p.keys() != {"version", "project", "environment", "grants", "repository",
                     "asset", "required", "checks", "enabled"}
            or p["version"] != 1 or p["environment"] != "local-demo"
            or not re.fullmatch(SLUG, p["project"])
            or not Path(p["repository"]).is_absolute()
            or not re.fullmatch(r"[a-zA-Z0-9_/.-]+", p["asset"])
            or ".." in Path(p["asset"]).parts or p["asset"].startswith("/")
            or type(p["enabled"]) is not bool
            or not isinstance(p["required"], list) or not set(GATES) <= set(p["required"])
            or not all(re.fullmatch(SLUG, gate) for gate in p["required"])
            or not isinstance(p["checks"], dict) or set(p["checks"]) - set(GATES)
            or any(v not in ("enabled", "disabled", "not_applicable") for v in p["checks"].values())
            or not isinstance(p["grants"], dict)
            or any(not isinstance(v, list) or set(v) - ACTIONS for v in p["grants"].values())):
        raise Denied("invalid release policy")
    return p


def actor():
    return f"uid-{os.geteuid()}"


def authorize(p, action, owner=None):
    if action not in p["grants"].get(owner or actor(), []):
        raise Denied(f"{action} outside the actor's local release authority")


def open_db(root):
    path = root / "state.sqlite"
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    private(path, stat.S_ISREG)
    db = sqlite3.connect(path, timeout=1.0, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


@contextmanager
def transaction(root):
    initial = policy(root)
    if not initial["grants"].get(actor()):
        raise Denied("actor outside the controller authority")
    db = open_db(root)
    try:
        db.execute("BEGIN IMMEDIATE")
        p = policy(root)
        if p != initial:
            raise Denied("policy changed while waiting for the controller")
        expected = tuple(p[k] for k in ("project", "environment", "repository", "asset"))
        db.execute("INSERT OR IGNORE INTO scope VALUES(1,?,?,?,?)", expected)
        if tuple(db.execute("SELECT project,environment,repository,asset FROM scope").fetchone()) != expected:
            raise Denied("controller storage belongs to a different project or target")
        yield db, p
        db.commit()
    finally:
        db.close()  # rolls back any uncommitted work, including a failed smoke check


def verify(p, data):
    result = {}
    try:
        document = json.loads(data)
        schema_ok = (isinstance(document, dict) and set(document) == {"message"}
                     and isinstance(document["message"], str) and bool(document["message"].strip()))
    except (UnicodeError, ValueError, RecursionError):
        schema_ok = False
    for gate in p["required"]:
        configured = p["checks"].get(gate)
        if configured == "enabled":
            if gate == "schema":
                result[gate] = "passed" if schema_ok else "failed"
            elif gate == "readback":
                try:
                    ok = data.decode("utf-8").encode("utf-8") == data and bool(data)
                except UnicodeError:
                    ok = False
                result[gate] = "passed" if ok else "failed"
        else:
            result[gate] = configured or "missing"
    return result


def git_blob(p, revision):
    if not re.fullmatch(SHA, revision):
        raise Denied("source must be a full Git commit")
    ref = revision + ":" + p["asset"]

    def git(*args):
        return subprocess.check_output(["git", "--no-replace-objects", "-C", p["repository"],
                                        *args], timeout=5, stderr=subprocess.DEVNULL)
    if git("cat-file", "-t", revision).strip() != b"commit":
        raise Denied("source must identify a commit")
    if git("cat-file", "-t", ref).strip() != b"blob" or int(git("cat-file", "-s", ref)) > LIMIT:
        raise Denied("asset must be a Git blob at most 64 KiB")
    return git("cat-file", "blob", ref)


def configuration(p):
    return digest(json.dumps(p, sort_keys=True, separators=(",", ":")).encode())


def stage(root, name, revision):
    if not re.fullmatch(SLUG, name):
        raise Denied("invalid candidate name")
    p = policy(root)
    authorize(p, "stage")
    data = git_blob(p, revision)
    with transaction(root) as (db, p_now):
        authorize(p_now, "stage")
        if p_now != p:
            raise Denied("policy changed while staging")
        checks = verify(p, data)
        row = (name, revision, digest(data), configuration(p), json.dumps(checks), data)
        db.execute("INSERT OR IGNORE INTO candidate VALUES(?,?,?,?,?,?)", row)
        if tuple(db.execute("SELECT * FROM candidate WHERE name=?", (name,)).fetchone()) != row:
            raise Denied("candidate name already identifies another build")
        document = bulletin_inventory(p, revision, data)
        db.execute("INSERT OR REPLACE INTO inventory VALUES(?,?)", (name, json.dumps(document)))
        previous = facts(db)["active"]
        try:
            prior = checked_inventory(db, p, previous) if previous else None
        except Denied as exc:
            gate = str(exc)
        else:
            delta = comparison(prior, document)
            db.execute("INSERT OR REPLACE INTO inventory_preview VALUES(?,?,?)",
                       (name, previous or "", json.dumps(delta)))
            gate = "passed"
        return {"sbom_gate": gate, "candidate": name, "source": revision, "sha256": digest(data), "gates": checks,
                "configuration": configuration(p)}


def parse(p, phrase):
    scope = re.escape(p["project"]) + " " + re.escape(p["environment"])
    patterns = {"promote": rf"promote ({SLUG}) in {scope}",
                "rollback": rf"roll back ({SLUG}) to ({SLUG}) in {scope}",
                "cancel": rf"cancel ([a-f0-9]{{32}}) in {scope}",
                "stop": rf"stop releases in {scope}"}
    for verb, pattern in patterns.items():
        match = re.fullmatch(pattern, phrase)
        if match:
            return verb, match.groups()
    raise Denied("ambiguous or out-of-scope request; supply the exact project, environment and target")


def facts(db):
    return db.execute("SELECT * FROM instance WHERE singleton=1").fetchone()


def candidate(db, name):
    row = db.execute("SELECT * FROM candidate WHERE name=?", (name,)).fetchone()
    if row is None:
        raise Denied("unknown candidate")
    return row


def bulletin_inventory(p, revision, content):
    # The JSON bulletin format ships one message. It carries no libraries or runtime.
    return inventory(content, p["asset"], revision, [])


def checked_inventory(db, p, name):
    asset = candidate(db, name)
    row = db.execute("SELECT document FROM inventory WHERE candidate=?", (name,)).fetchone()
    if not row:
        raise Denied(f"SBOM missing for {name}; restage its pinned build")
    expected = bulletin_inventory(p, asset["source"], asset["content"])
    if digest(asset["content"]) != asset["digest"] or row["document"] != json.dumps(expected):
        raise Denied(f"SBOM mismatch for {name}; restage and review")
    return expected


def checked_change(db, p, name, previous, require_preview=True):
    current = checked_inventory(db, p, name)
    prior = checked_inventory(db, p, previous) if previous else None
    delta = comparison(prior, current)
    if require_preview:
        saved = db.execute("SELECT delta FROM inventory_preview WHERE candidate=? AND predecessor=?",
                           (name, previous or "")).fetchone()
        if not saved or saved["delta"] != json.dumps(delta):
            raise Denied("SBOM comparison missing or changed; restage against the active release")
    return {"previous": previous, "previous_sbom": prior, "current_sbom": current, "inventory_change": delta}


def eligibility(db, p, action, target, previous):
    instance = facts(db)
    if instance["stopped"] or not p["enabled"]:
        raise Denied("release dispatch stopped or disabled")
    row = candidate(db, target)
    if row["config"] != configuration(p):
        raise Denied("configuration changed; stage a new candidate")
    if digest(row["content"]) != row["digest"]:
        raise Denied("artifact digest mismatch")
    checks = verify(p, row["content"])
    for gate, state in checks.items():
        if state != "passed" or json.loads(row["gates"]).get(gate) != "passed":
            raise Denied(f"{gate}: {state}")
    if action == "rollback":
        if instance["active"] != previous or instance["previous"] != target:
            raise Denied("recovery requires the active release and its immediate predecessor")
    elif instance["active"] == target:
        raise Denied("candidate is already active")
    elif instance["active"] != previous:
        raise Denied("active release changed since request")
    return checked_change(db, p, target, previous, require_preview=action == "promote")


def receipt(db, operation_id):
    row = db.execute("SELECT * FROM operation WHERE id=?", (operation_id,)).fetchone()
    if row is None:
        raise Denied("unknown operation")
    detail = dict(row)
    detail["evidence"] = f"operation/{operation_id}"
    return detail


def request(root, key, phrase):
    if not re.fullmatch(SLUG, key):
        raise Denied("invalid delivery key")
    with transaction(root) as (db, p):
        action, args = parse(p, phrase)
        authorize(p, action)
        old = db.execute("SELECT id,phrase FROM operation WHERE actor=? AND request_key=?",
                         (actor(), key)).fetchone()
        if old:
            if old["phrase"] != phrase:
                raise Denied("delivery key reused for another command")
            return receipt(db, old["id"])
        operation_id = uuid.uuid4().hex
        target = args[-1] if args else None
        previous = args[0] if action == "rollback" else facts(db)["active"]
        state, reason = "queued", ""
        if action == "stop":
            db.execute("UPDATE instance SET stopped=1")
            db.execute("UPDATE operation SET state='blocked',reason='release stop' WHERE state='queued'")
            state = "verified"
        elif action == "cancel":
            job = receipt(db, target)
            if job["state"] != "queued":
                raise Denied("operation already at a terminal boundary")
            db.execute("UPDATE operation SET state='cancelled' WHERE id=?", (target,))
            state = "verified"
        else:
            try:
                if db.execute("SELECT count(*) FROM operation WHERE state='queued'").fetchone()[0] >= 32:
                    raise Denied("release queue limit reached")
                eligibility(db, p, action, target, previous)
            except Denied as exc:
                state, reason = "blocked", str(exc)
        db.execute("INSERT INTO operation VALUES(?,?,?,?,?,?,?,?,?)",
                   (operation_id, actor(), key, phrase, action, target, previous, state, reason))
        return receipt(db, operation_id)


def active_bytes(db):
    active = facts(db)["active"]
    if active is None:
        raise Denied("no active release")
    row = candidate(db, active)
    if digest(row["content"]) != row["digest"]:
        raise Denied("running artifact digest mismatch")
    return row["content"]


def work(root, operation_id):
    with transaction(root) as (db, p):
        authorize(p, "work")
        job = receipt(db, operation_id)
        if job["state"] != "queued":
            return job
        try:
            authorize(p, job["action"], job["actor"])
            change = eligibility(db, p, job["action"], job["target"], job["previous"])
        except Denied as exc:
            db.execute("UPDATE operation SET state='blocked',reason=? WHERE id=?", (str(exc), operation_id))
        else:
            db.execute("SAVEPOINT publication")
            try:
                db.execute("UPDATE instance SET previous=active,active=?", (job["target"],))
                checks = verify(p, active_bytes(db))
                if any(state != "passed" for state in checks.values()):
                    raise Denied("post-promotion smoke check failed")
            except Denied as exc:
                db.execute("ROLLBACK TO publication")
                db.execute("UPDATE operation SET state='failed',reason=? WHERE id=?", (str(exc), operation_id))
            else:
                if job["action"] == "promote":
                    entry = {"candidate": job["target"], "operation": operation_id, **change}
                    db.execute("INSERT OR IGNORE INTO release_entry VALUES(?,?,?)",
                               (job["target"], operation_id, json.dumps(entry)))
                db.execute("UPDATE operation SET state='released' WHERE id=?", (operation_id,))
            db.execute("RELEASE publication")
        return receipt(db, operation_id)


def candidate_report(db, p, name):
    row = candidate(db, name)
    active = facts(db)["active"]
    shipped = db.execute("SELECT entry FROM release_entry WHERE candidate=?", (name,)).fetchone()
    inventory_info = {"shipped": json.loads(shipped["entry"])} if shipped else {}
    try:
        bom = checked_inventory(db, p, name)
        if active == name and shipped:
            # Show the comparison against the predecessor at publication, even after rollback.
            entry = inventory_info["shipped"]
            change = checked_change(db, p, name, entry["previous"])
            if any(entry[key] != value for key, value in change.items()):
                raise Denied("SBOM evidence differs from the shipped entry")
        else:
            change = checked_change(db, p, name, active)
        inventory_info.update(sbom_gate="passed", sbom=bom, inventory_change=change["inventory_change"])
    except Denied as exc:
        inventory_info.update(sbom_gate="blocked", reason=str(exc))
    return {**inventory_info, "name": name, "source": row["source"], "sha256": row["digest"], "configuration": row["config"],
            "gates": json.loads(row["gates"]), "project": p["project"], "environment": p["environment"],
            "evidence": f"candidate/{name}"}


def inspect_candidate(root, name):
    with transaction(root) as (db, p):
        authorize(p, "inspect")
        return candidate_report(db, p, name)


def inspect(root, operation_id=None):
    with transaction(root) as (db, p):
        authorize(p, "inspect")
        if operation_id:
            result = receipt(db, operation_id)
            if result["action"] in ("promote", "rollback"):
                exists = db.execute("SELECT 1 FROM candidate WHERE name=?", (result["target"],)).fetchone()
                result["candidate"] = candidate_report(db, p, result["target"]) if exists else None
            return result
        return {"project": p["project"], "environment": p["environment"], **dict(facts(db)),
                "operations": [dict(x) for x in db.execute(
                    "SELECT id,action,target,state,reason FROM operation ORDER BY rowid DESC LIMIT 50")]}


def changelog(root):
    with transaction(root) as (db, p):
        authorize(p, "inspect")
        return [json.loads(row["entry"]) for row in db.execute("SELECT entry FROM release_entry ORDER BY rowid")]


def run(root):
    with transaction(root) as (db, p):
        authorize(p, "inspect")
        return active_bytes(db)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path, help="private controller directory")
    cmds = parser.add_subparsers(dest="command", required=True)
    stage_args = cmds.add_parser("candidate")
    stage_args.add_argument("name")
    stage_args.add_argument("revision")
    request_args = cmds.add_parser("request")
    request_args.add_argument("delivery_key")
    request_args.add_argument("phrase")
    cmds.add_parser("work").add_argument("operation_id")
    cmds.add_parser("inspect").add_argument("operation_id", nargs="?")
    cmds.add_parser("show").add_argument("candidate")
    cmds.add_parser("run")
    cmds.add_parser("changelog")
    a = parser.parse_args()
    try:
        if a.command == "run":
            sys.stdout.buffer.write(run(a.root))
            return 0
        if a.command == "changelog":
            result = {"entries": changelog(a.root)}
        elif a.command == "candidate":
            result = stage(a.root, a.name, a.revision)
        elif a.command == "show":
            result = inspect_candidate(a.root, a.candidate)
        elif a.command == "request":
            result = request(a.root, a.delivery_key, a.phrase)
        elif a.command == "work":
            result = work(a.root, a.operation_id)
        else:
            result = inspect(a.root, a.operation_id)
        print(json.dumps(result, sort_keys=True))
        return 2 if result.get("state") in ("blocked", "failed") else 0
    except (Denied, OSError, sqlite3.Error, subprocess.SubprocessError, ValueError, TypeError, KeyError) as error:
        print(json.dumps({"state": "blocked", "reason": str(error)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
