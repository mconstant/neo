"""Authenticated local fixture replay over immutable job revisions."""
import hashlib
import json
import os
import subprocess
import time
from pathlib import Path

from . import runner

FILES = ("dataset", "rubric", "configuration", "observations")


def offline_git():
    return {**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "",
            "GIT_NO_REPLACE_OBJECTS": "1", "GIT_TERMINAL_PROMPT": "0"}


def git_budget():
    return 5


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        runner.require(key not in result, "duplicate evaluation field")
        result[key] = value
    return result


def snapshot(tree, sha, suite, names, budget=git_budget):
    runner.require(runner.identifier(suite), "invalid suite")
    values = {}
    for name in names:
        path = f"evaluations/{suite}/{name}.json"
        entry = subprocess.check_output(["git", "--no-replace-objects", "-C", tree, "ls-tree",
                                         "-l", sha, "--", path], timeout=budget(), env=offline_git()).decode()
        if not entry:
            continue
        mode, kind, oid, size = entry.split("\t")[0].split()
        runner.require(mode == "100644" and kind == "blob" and int(size) <= 262144,
                       "evaluation inputs must be regular files up to 256 KiB")
        data = subprocess.check_output(["git", "--no-replace-objects", "-C", tree,
                                       "cat-file", "blob", oid], timeout=budget(), env=offline_git())
        values[name] = json.loads(data, object_pairs_hook=unique_object)
    return values


def load_inputs(tree, sha, suite, budget):
    try:
        values = snapshot(tree, sha, suite, FILES, budget)
        runner.canonical(values)  # Reject non-finite numbers before binding a receipt.
        return values, None
    except (ValueError, TypeError, RecursionError, OSError, subprocess.SubprocessError) as exc:
        return {}, f"invalid evaluation inputs at {sha}: {type(exc).__name__}"


def identity(project, job, revision, suite, policy, effective, inputs, prior):
    sources = [Path(__file__), Path(runner.__file__), Path(__file__).parents[2] / "codex/control.py"]
    return {"version": 1, "project": project, "job": job["id"], "suite": suite,
            "candidate_sha": revision, "baseline_sha": job["base"], "source": "synthetic-replay",
            "runner_version": runner.VERSION, "grader_version": runner.VERSION,
            "adapter_digest": runner.digest([hashlib.sha256(p.read_bytes()).hexdigest() for p in sources]),
            "policy_digest": runner.digest([policy, effective]),
            "input_digests": {k: runner.digest(v) for k, v in inputs.items()},
            "baseline_input_digests": {k: runner.digest(v) for k, v in prior.items()}}


def configuration(doc):
    fields = {"prompt", "requested_model", "parameters"}
    runner.mapping(doc, fields, fields)
    runner.require(isinstance(doc["prompt"], str) and isinstance(doc["requested_model"], str)
                   and isinstance(doc["parameters"], dict), "invalid experiment configuration")
    return {"prompt_digest": runner.digest(doc["prompt"]), "configuration_digest": runner.digest(doc),
            "requested_model": doc["requested_model"], "resolved_model": runner.UNKNOWN,
            "provider": runner.UNKNOWN}


def report(binding, inputs, prior, policy, guard, prior_error=None):
    missing = sorted(set(FILES) - inputs.keys())
    if missing:
        return {"status": "blocked", "missing_inputs": missing, "gate": "blocked"}
    dataset, rubric = inputs["dataset"], inputs["rubric"]
    model = configuration(inputs["configuration"])
    candidate = runner.replay(dataset, rubric, inputs["observations"], guard)
    baseline = None
    comparison = None
    baseline_model = None
    baseline_status = "missing"
    same_cases = all(k in prior and runner.digest(prior[k]) == runner.digest(inputs[k])
                     for k in ("dataset", "rubric"))
    if prior and not same_cases:
        baseline_status = "stale"
    if prior_error:
        baseline_status = "blocked"
    elif same_cases and "observations" in prior and "configuration" in prior:
        try:
            baseline_model = configuration(prior["configuration"])
            baseline = runner.replay(dataset, rubric, prior["observations"], guard)
            comparison = runner.compare(baseline, candidate)
            baseline_status = baseline["status"]
        except (ValueError, TypeError, KeyError, OverflowError, RecursionError) as exc:
            baseline_status, prior_error = "blocked", str(exc)[:256]
    guard()
    pinned = all(policy.get(k + "_digest") == binding["input_digests"][k] for k in ("dataset", "rubric"))
    verdict = runner.gate(candidate, comparison, policy.get("thresholds", {}))
    return {"status": candidate["status"] if pinned else "unverified", "model": model, "candidate": candidate,
            "baseline_status": baseline_status, "baseline_error": prior_error, "baseline": baseline,
            "baseline_model": baseline_model, "comparison": comparison, "approved_contract": pinned,
            "gate": verdict if pinned else "blocked"}


def command(ctrl, action, project, request, suite):
    mutating = action == "eval-run"
    permission = "eval_run" if mutating else "status"
    runner.require(runner.identifier(suite), "invalid suite")
    ctrl.policy(project, permission)
    with ctrl.lock(project, request), ctrl.db() as db:
        policy, _, _ = ctrl.policy(project, permission)
        flags = ctrl.job_effective(db, project, request, permission)["features"]
        registered = policy["settings"].get("evaluations", {})
        runner.require(suite in registered, "unregistered suite")
        row = db.execute("select * from job where project=? and id=?", (project, request)).fetchone()
        runner.require(row and row["state"] != "allocating" and
                       (not mutating or row["state"] != "completed"), "job unavailable")
        required = "eval_gate" in policy["required_gates"]
        state = flags.get("eval_run", "disabled")
        gate_state = flags.get("eval_gate", "disabled")
        summary = {"project": project, "job": request, "suite": suite, "required": required,
                   "promotion_authority": "none", "measurement": "fixture replay",
                   "agent_execution": "unverified", "input_scope": "committed Git objects"}
        if state != "enabled":
            return {**summary, "status": state, "gate": "blocked" if required or gate_state == "enabled" else gate_state}
        receipt = ctrl.state / f"{project}.{request}.eval.{suite}.json"
        deadline = time.monotonic() + min(30, policy["limits"]["codex_seconds"]
                                         if "codex_seconds" in policy["limits"] else policy["limits"].get("worker_seconds", 30))

        def guard():
            current, _, _ = ctrl.policy(project, permission)
            runner.require(time.monotonic() < deadline, "evaluation timed out")
            runner.require(current == policy and ctrl.job_effective(db, project, request, permission)
                           ["features"] == flags, "evaluation controls changed or stopped")

        def budget():
            guard()
            return max(0.001, min(5, deadline - time.monotonic()))

        revision = ctrl.source_revision(project, row, git_env=offline_git(), git_budget=budget)
        inputs, input_error = load_inputs(row["tree"], revision, suite, budget)
        prior, prior_error = load_inputs(row["tree"], row["base"], suite, budget)
        binding = identity(project, row, revision, suite, policy, flags, inputs, prior)
        key = runner.digest(binding)

        def confirm_current():
            guard()
            runner.require(ctrl.source_revision(project, row, git_env=offline_git(), git_budget=budget) == revision, "candidate changed")
            guard()

        if receipt.exists():
            previous = json.loads(receipt.read_text())
            if key == previous["run_id"]:
                db.execute("begin immediate")
                confirm_current()
                return previous
            if not mutating:
                return {**summary, "status": "stale", "gate": "blocked", "previous_run_id": previous["run_id"]}
        if not mutating:
            return {**summary, "status": "pending", "gate": "blocked" if required or gate_state == "enabled" else gate_state}
        ctrl.begin_attempt(db, project, request, "eval_run", key, policy)
        db.commit()
        try:
            runner.require(not input_error, input_error)
            result = report(binding, inputs, prior, registered[suite], guard, prior_error)
        except (ValueError, KeyError, TypeError, OverflowError, RecursionError) as exc:
            result = {"status": "blocked", "gate": "blocked", "reason": str(exc)[:256]}
        db.execute("begin immediate")
        confirm_current()
        result["fixture_verdict"] = result["gate"] if gate_state == "enabled" else gate_state
        if result["gate"] == "passed":
            result.update(gate="blocked" if required else "informational",
                          gate_reason="independent execution evidence required for authoritative success")
        if gate_state != "enabled":
            result["gate"] = "blocked" if required else gate_state
        evidence = {**summary, **binding, **result, "run_id": key}
        ctrl.save(receipt, evidence)
        return evidence
