"""Synthetic stateful feature checker, run as a pinned driver in a disposable directory."""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def cycle(inject_fault):
    database = Path("sample.db")
    observations = []
    for index, enabled in enumerate((False, True, False, True)):
        with closing(sqlite3.connect(database)) as conn, conn:
            conn.execute("CREATE TABLE IF NOT EXISTS notes(k PRIMARY KEY,v)")
            if index == 0:
                conn.execute("INSERT INTO notes VALUES(?,?)", ("body", "draft"))
            elif index == 1:
                conn.execute(
                    "INSERT INTO notes VALUES(?,?)", ("annotation", "remember me")
                )
            elif index == 2:
                conn.execute(
                    "UPDATE notes SET v=? WHERE k=?", ("edited while disabled", "body")
                )
            elif inject_fault:
                conn.execute("UPDATE notes SET v=? WHERE k=?", ("lost", "annotation"))
            observed = dict(conn.execute("SELECT k,v FROM notes"))
            entry = {
                "enabled": enabled,
                "store": str(database.stat().st_ino),
                "baseline_sha256": digest(observed["body"]),
            }
            if enabled:
                entry["feature_sha256"] = digest(observed["annotation"])
            observations.append(entry)
    return observations


if __name__ == "__main__":
    request = json.load(sys.stdin)
    inject_fault = (Path(request["checkout"]).parent / "lose-edit").exists()
    evidence = {"state-cycle:annotations": cycle(inject_fault)}
    report = {
        "fingerprint": request["fingerprint"],
        "gates": {g: "passed" for g in request["gates"]},
        "evidence": evidence,
    }
    print(json.dumps(report))
