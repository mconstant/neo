"""Run one quality adapter. Non-passing states use a nonzero exit code."""
import argparse
import json
import sys
from pathlib import Path

from browser import artifact_store, browser_journey, passive
from findings import PrivateGitHub, file_demo
from monkey import run_monkey


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--store", type=Path, default=Path(".quality-evidence"))
    ap.add_argument("--stop-file", type=Path)
    sub = ap.add_subparsers(dest="task", required=True)
    browser = sub.add_parser("browser")
    browser.add_argument("--enable", action="store_true")
    browser.add_argument("--no-video", action="store_true")
    sub.add_parser("passive")
    sub.add_parser("pairwise")
    monkey = sub.add_parser("monkey")
    monkey.add_argument("--demo", action="store_true")
    monkey.add_argument("--seed", type=int, default=0)
    monkey.add_argument("--events", type=int, default=128)
    monkey.add_argument("--seconds", type=float, default=2)
    file = sub.add_parser("file-demo")
    file.add_argument("--policy", type=Path, required=True)
    file.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    if args.stop_file and args.stop_file.exists():
        return {"status": "stopped"}
    if args.task == "browser":
        return browser_journey(args.store, args.enable, not args.no_video, args.stop_file)
    if args.task == "monkey":
        return run_monkey(args.seed, args.events, args.seconds, args.stop_file, args.demo)
    if args.task == "passive":
        return passive()
    if args.task == "pairwise":
        from pairwise import cover
        return cover(artifact_store(args.store), args.stop_file)
    policy = json.loads(args.policy.read_text())
    return file_demo(PrivateGitHub(policy), artifact_store(args.store) / "findings.db", args.seed)


if __name__ == "__main__":
    try:
        result = main()
    except Exception as exc:
        # Host/setup failures receive a distinct status. GitHub credential output is never printed.
        result = {"status": "error", "error": type(exc).__name__, "detail": str(exc)[:500]}
    print(json.dumps(result, indent=2))
    sys.exit(0 if result["status"] in {"passed", "created", "deduplicated"} else 1)
