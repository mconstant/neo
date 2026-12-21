"""CI replay of approved synthetic captures from a committed tree. No provider transport."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from evaluations import benchmark_job as bench, benchmark_report, benchmark_view, experiment, job, runner


def replay(repo, project, suite, policy, revision="HEAD"):
    sha = subprocess.check_output(
        ["git", "-C", repo, "rev-parse", "--verify", "--end-of-options", revision + "^{commit}"],
        env=job.offline_git(),
        text=True,
    ).strip()
    manifest, suites, mock = bench.load(repo, sha, suite)
    package = bench.package_id(manifest, suites, mock)
    registration = policy["settings"]["benchmarks"][suite]
    runner.require(
        policy["project"] == project and registration["package_digest"] == package,
        "fixture differs from project registration",
    )
    runner.require(
        all(
            bench.eligibility(arm, policy, "", registration, False)[0] == "observed"
            and arm["location"] == "mock"
            for arm in manifest["arms"]
        ),
        "CI accepts fixture arms only",
    )
    runner.require(
        all(value <= registration["limits"][k] for k, value in manifest["budget"].items()),
        "budget exceeds registration",
    )
    binding = {
        "project": project,
        "experiment": suite,
        "job": "offline-ci",
        "candidate_sha": sha,
        "baseline_sha": None,
        "package_digest": package,
        "adapter_digest": bench.source_id(),
        "policy_digest": runner.digest(policy),
        "live": False,
    }
    result = experiment.execute(
        manifest,
        suites,
        lambda arm, name, index, data: bench.mock_response(mock, arm, name, index),
        lambda: None,
    )
    result["analysis"] = benchmark_report.analyze(result, registration.get("advice"))
    complete = all(v["complete"] for g in result["analysis"].values() for v in g["arms"].values())
    return benchmark_view.seal(
        {
            **binding,
            "blind_export": registration.get("blind_export", "disabled"),
            "run_id": runner.digest(binding),
            "status": "measured" if complete else "incomplete",
            "source": "offline-ci-capture-replay",
            **result,
        }
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("repo", type=Path)
    ap.add_argument("project")
    ap.add_argument("experiment")
    ap.add_argument("policy", type=Path)
    ap.add_argument("--revision", default="HEAD")
    args = ap.parse_args()
    print(
        json.dumps(
            replay(
                args.repo,
                args.project,
                args.experiment,
                json.loads(args.policy.read_bytes()),
                args.revision,
            ),
            indent=2,
        )
    )
