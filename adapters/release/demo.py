#!/usr/bin/env python3
"""Exercise the installed CLI from an empty, dedicated synthetic environment."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

import controller


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="new path to keep the local demonstration")
    args = parser.parse_args()
    target = args.directory.absolute()
    target.mkdir(mode=0o700)
    repo = target / "source"
    state = target / "controller"
    repo.mkdir()
    state.mkdir(mode=0o700)
    os.umask(0o077)

    def git(*args):
        return subprocess.check_output(["git", "-C", repo, *args], text=True).strip()

    git("init", "-q")
    policy = {"version": 1, "project": "home", "environment": "local-demo", "enabled": True,
              "grants": {controller.actor(): sorted(controller.ACTIONS)}, "repository": str(repo),
              "asset": "bulletin.json", "required": ["schema", "readback"],
              "checks": {"schema": "enabled", "readback": "enabled"}}
    (state / "policy.json").write_text(json.dumps(policy, indent=2) + "\n")

    def cli(*args, root=state, raw=False):
        command = [sys.executable, str(Path(controller.__file__)), "--root", str(root), *args]
        output = subprocess.check_output(command)
        return output if raw else json.loads(output)

    operations = []
    builds = {}

    def deploy(key, phrase):
        first = cli("request", key, phrase)
        replay = cli("request", key, phrase)
        if first != replay or first["state"] != "queued":
            raise RuntimeError("duplicate delivery or queue state mismatch")
        result = cli("work", first["id"])
        if result["state"] != "released":
            raise RuntimeError("worker did not verify promotion")
        receipt = cli("inspect", result["id"])
        receipt["actor"] = "synthetic-local-operator"  # public evidence omits host-specific UID
        operations.append(receipt)

    # The runtime is a local static bulletin. User data remains on a separate volume/directory.
    user_data = target / "user-data"
    user_data.mkdir()
    journal = user_data / "entry"
    journal.write_bytes(b"synthetic journal record\n")
    before = hashlib.sha256(journal.read_bytes()).hexdigest()
    for name in ("blue", "green"):
        content = (json.dumps({"message": f"synthetic bulletin {name}"}) + "\n").encode()
        (repo / "bulletin.json").write_bytes(content)
        git("add", "bulletin.json")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "-qm", f"test: create {name} bulletin")
        builds[name] = cli("candidate", name, git("rev-parse", "HEAD"))
        deploy("deliver-" + name, f"promote {name} in home local-demo")
        if cli("run", raw=True) != content:
            raise RuntimeError("installed bytes differ from build")
    deploy("recover-blue", "roll back green to blue in home local-demo")
    recovered = controller.digest(cli("run", raw=True))
    after = hashlib.sha256(journal.read_bytes()).hexdigest()
    if recovered != builds["blue"]["sha256"] or before != after:
        raise RuntimeError("recovery identity mismatch")

    # SQLite online backup produces a consistent snapshot for a recovery rehearsal.
    restored = target / "restored"
    restored.mkdir(mode=0o700)
    shutil.copy2(state / "policy.json", restored / "policy.json")
    source_db = sqlite3.connect(state / "state.sqlite")
    destination_db = sqlite3.connect(restored / "state.sqlite")
    try:
        source_db.backup(destination_db)
    finally:
        destination_db.close()
        source_db.close()
    if controller.digest(cli("run", root=restored, raw=True)) != recovered:
        raise RuntimeError("restored state failed readback")
    entries = cli("changelog")["entries"]
    if (len(entries) != 2 or entries != cli("changelog", root=restored)["entries"]
            or not entries[0]["inventory_change"]["baseline"]
            or entries[1]["inventory_change"]["summary"] != "No component changes."):
        raise RuntimeError("release changelog missing or restore did not preserve the exact inventories")
    report = {"changelog": entries, "environment": "isolated synthetic local-demo", "builds": builds, "operations": operations,
              "restored_sha256": recovered, "user_data_before": before, "user_data_after": after,
              "restored_from_backup": True, "active": cli("inspect")["active"]}
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
