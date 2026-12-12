"""Require distinct, freshly exercised acceptance scenarios for each changed catalog feature."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile


def load(path):
    data = path.read_bytes()
    doc = json.loads(data)
    if doc.get("version") != 1 or not isinstance(doc.get("features"), dict):
        raise ValueError(f"{path.name}: expected a version 1 feature map")
    return doc["features"], hashlib.sha256(data).hexdigest()


def contracts(previous, current, rules):
    required = {}
    for name in sorted(previous.keys() | current.keys()):
        if name in previous and name in current and previous[name] == current[name]:
            continue
        states = [catalog[name] for catalog in (previous, current) if name in catalog]
        for state in states:
            if (not isinstance(state, dict) or type(state.get("default")) is not bool
                    or type(state.get("stateful", False)) is not bool):
                raise ValueError(f"{name}: invalid feature default or persistence declaration")
        rule = rules.get(name)
        if not isinstance(rule, dict) or type(rule.get("stateful")) is not bool:
            raise ValueError(f"{name}: missing contract or explicit stateful declaration")
        if any(s.get("stateful", False) for s in states) and not rule["stateful"]:
            raise ValueError(f"{name}: this contract requires a stateful roundtrip")
        modes = ["baseline", "off", "on"]
        if rule["stateful"]:
            modes.append("roundtrip")
        if set(rule) != {"stateful", *modes}:
            raise ValueError(f"{name}: contract must register {', '.join(modes)} and stateful")
        names = [rule[key] for key in modes]
        if any(not isinstance(s, str) or not s.strip() for s in names) or len(set(names)) != len(names):
            raise ValueError(f"{name}: each mode requires a distinct concrete scenario")
        change = "changed"
        if name not in previous:
            change = "added"
        elif name not in current:
            change = "retired"
        required[name] = {"change": change, "modes": {key: rule[key] for key in modes}}
    return required


def passed_scenarios(report):
    rows = {}
    for feature in json.loads(report):
        for scenario in feature["elements"]:
            if scenario["type"] == "background":
                continue
            name = scenario["name"]
            steps = scenario.get("steps", [])
            if (scenario.get("status") != "passed" or not steps
                    or any(step.get("result", {}).get("status") != "passed" or not step.get("match") for step in steps)):
                raise ValueError(f"incomplete scenario: {name}")
            if name in rows:
                raise ValueError(f"ambiguous duplicate scenario name: {name}")
            rows[name] = {"scenario": name, "steps": len(steps), "location": scenario["location"],
                          "checks_outcome": any(step["step_type"] == "then" for step in steps)}
        if feature.get("status") != "passed":
            raise ValueError(f"incomplete feature: {feature['name']}")
    if not rows:
        raise ValueError("registered suite did not execute any scenarios")
    return rows


def check(previous, current, contract_file, suite):
    before, old_digest = load(previous)
    after, new_digest = load(current)
    rules, contract_digest = load(contract_file)
    changed = contracts(before, after, rules)
    receipt = {"status": "not_applicable", "features": changed, "previous_sha256": old_digest,
               "current_sha256": new_digest, "contracts_sha256": contract_digest}
    if not changed:
        return receipt
    suite = suite.resolve(strict=True)
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "behave.json"
        process = subprocess.run([sys.executable, "-I", "-m", "behave", "-f", "json", "-o", str(report),
                                  str(suite)], cwd=suite.parent, timeout=300)
        if process.returncode:
            raise ValueError(f"registered Behave suite exited {process.returncode}")
        data = report.read_bytes()
        scenarios = passed_scenarios(data)
    for feature, change in changed.items():
        for mode, name in change["modes"].items():
            if name not in scenarios or not scenarios[name]["checks_outcome"]:
                raise ValueError(f"{feature}: {mode} lacks a passed scenario with an outcome check: {name}")
            change["modes"][mode] = scenarios[name]
    receipt.update(status="passed", behave_sha256=hashlib.sha256(data).hexdigest(), scenarios=len(scenarios))
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("previous", "current", "contracts", "suite"):
        parser.add_argument("--" + arg, required=True, type=Path)
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    try:
        receipt = check(args.previous, args.current, args.contracts, args.suite)
    except (ValueError, TypeError, AttributeError, KeyError, OSError, subprocess.SubprocessError) as exc:
        receipt = {"status": "blocked", "reason": str(exc)}
    output = json.dumps(receipt, sort_keys=True, indent=2) + "\n"
    if args.receipt:
        with tempfile.NamedTemporaryFile(mode="w", dir=args.receipt.parent, delete=False) as tmp:
            tmp.write(output)
        Path(tmp.name).replace(args.receipt)
    failed = receipt["status"] == "blocked"
    print(output, file=sys.stderr if failed else sys.stdout, end="")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
