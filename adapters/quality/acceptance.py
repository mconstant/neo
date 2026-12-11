"""Execute every Gherkin step and fail closed on missing, skipped or undefined results."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

if sys.flags.optimize:
    sys.exit("Acceptance requires enabled assertions")

root = Path(__file__).resolve().parent
with tempfile.TemporaryDirectory() as tmp:
    report = Path(tmp) / "results.json"
    proc = subprocess.run([sys.executable, "-m", "behave", "-f", "json", "-o", str(report), "features"],
                          cwd=root, timeout=90)
    if proc.returncode:
        if report.exists():
            print(report.read_text(), file=sys.stderr)
        sys.exit(proc.returncode)
    scenarios = [s for feature in json.loads(report.read_text()) for s in feature["elements"]]
    if not scenarios or any(not s["steps"] or s["status"] != "passed" or any(
            step.get("result", {}).get("status") != "passed" for step in s["steps"]) for s in scenarios):
        sys.exit("Incomplete acceptance evidence")
    print(f"{len(scenarios)} scenarios, {sum(len(s['steps']) for s in scenarios)} steps passed")
