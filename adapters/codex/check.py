"""Run the complete requested Behave directory and reject skipped or undefined steps."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile

directory = Path(sys.argv[1]).resolve()
with tempfile.TemporaryDirectory() as tmp:
    report = Path(tmp) / "behave.json"
    subprocess.run(
        [
            sys.executable,
            "-m",
            "behave",
            "-f",
            "json",
            "-o",
            str(report),
            str(directory),
        ],
        check=True,
    )
    features = json.loads(report.read_text())
    scenarios = [s for f in features for s in f["elements"] if s["type"] == "scenario"]
    if not scenarios or any(
        s["status"] != "passed"
        or not s["steps"]
        or any(step.get("result", {}).get("status") != "passed" for step in s["steps"])
        for s in scenarios
    ):
        sys.exit("Incomplete acceptance evidence")
    print(
        f"{len(scenarios)} scenarios, {sum(len(s['steps']) for s in scenarios)} steps passed"
    )
