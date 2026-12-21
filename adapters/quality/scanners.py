"""Independent scanner gates for the committed Python quality adapter."""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def scan(name, full=False):
    scope = ROOT.parent if full else ROOT
    run = subprocess.run(["git", "ls-files", "-z", "--", "."], cwd=scope, capture_output=True,
                         check=True, timeout=10)
    tracked = [os.fsdecode(p) for p in run.stdout.split(b"\0") if p]
    if not tracked:
        raise ValueError("Empty scan scope")
    if name == "sast":
        # Keep all severity levels visible. Medium and high findings block this gate.
        cmd = ["bandit", "-q", "-f", "json", *[p for p in tracked if p.endswith(".py")]]
    elif name == "dependency":
        cmd = ["pip-audit", "--strict", "--disable-pip", "--no-deps", "-r", str(ROOT / "requirements.txt"), "-f", "json"]
    else:
        cmd = ["detect-secrets", "scan", "--no-verify", *tracked]
    proc = subprocess.run(cmd, cwd=scope, capture_output=True, timeout=90)
    if proc.returncode not in (0, 1) or not proc.stdout:
        raise RuntimeError(f"{name} scanner exit {proc.returncode}; setup requires inspection")
    data = json.loads(proc.stdout)
    if name == "sast":
        if data["errors"] or not data["metrics"].get("_totals", {}).get("loc", 0):
            raise RuntimeError("Bandit could not analyze the source files")
        hits = [{"rule": r["test_id"], "severity": r["issue_severity"], "file": r["filename"],
                 "line": r["line_number"]} for r in data["results"]]
        blocking = sum(r["severity"] in {"MEDIUM", "HIGH"} for r in hits)
    elif name == "dependency":
        deps = data["dependencies"]
        if not deps or any("skip_reason" in d for d in deps):
            raise RuntimeError("Dependency audit skipped one or more packages")
        hits = [{"package": d["name"], "advisory": v["id"]} for d in deps for v in d["vulns"]]
        blocking = len(hits)
    else:
        if proc.returncode != 0 or not data["plugins_used"]:
            raise RuntimeError("Secret scan incomplete")
        hits = [{"file": path, "rule": hit["type"], "line": hit["line_number"]}
                for path, group in data["results"].items() for hit in group]
        blocking = len(hits)
    if proc.returncode == 1 and not hits:
        raise RuntimeError(f"{name} failed without a valid findings report")
    return dict(gate=name, status="finding" if blocking else "passed", findings=hits, blocking=blocking)


def checked_scan(name, full=False):
    try:
        return scan(name, full)
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        return {"gate": name, "status": "error", "reason": str(exc)[:200]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gate", choices=["sast", "dependency", "secrets"])
    parser.add_argument("--all-adapters", action="store_true")
    args = parser.parse_args()
    report = checked_scan(args.gate, args.all_adapters)
    print(json.dumps(report, indent=2))
    sys.exit(0 if report["status"] == "passed" else 1)
