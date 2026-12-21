"""Authenticated local fixture replay over immutable job revisions."""
import hashlib
import json
import subprocess
import time
from pathlib import Path

from . import runner

FILES = ("dataset", "rubric", "configuration", "observations")
EMPTY_CAPTURE = {"version": 1, "trials": {}}


def snapshot(tree, sha, suite, names):
    runner.require(runner.identifier(suite), "invalid suite")
    values = {}
    for name in names:
        path = f"evaluations/{suite}/{name}.json"
        entry = subprocess.check_output(["git", "--no-replace-objects", "-C", tree, "ls-tree",
                                         "-l", sha, "--", path], timeout=5).decode()
        if not entry:
            continue
        mode, kind, oid, size = entry.split("\t")[0].split()
        runner.require(mode == "100644" and kind == "blob" and int(size) <= 262144,
                       "evaluation inputs must be regular files up to 256 KiB")
        data = subprocess.check_output(["git", "--no-replace-objects", "-C", tree,
                                       "cat-file", "blob", oid], timeout=5)
        values[name] = json.loads(data)
    return values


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


def report(binding, inputs, prior, policy, guard):
    missing = sorted(set(FILES) - inputs.keys())
    if missing:
        return {"status": "blocked", "missing_inputs": missing, "gate": "blocked"}
    dataset, rubric = inputs["dataset"], inputs["rubric"]
    model = configuration(inputs["configuration"])
    candidate = runner.replay(dataset, rubric, inputs["observations"], guard)
    baseline = None
    comparison = None
    baseline_model = None
    if "observations" in prior and "configuration" in prior:
        baseline_model = configuration(prior["configuration"])
        baseline = runner.replay(dataset, rubric, prior["observations"], guard)
        comparison = runner.compare(baseline, candidate)
    pinned = all(policy.get(k + "_digest") == binding["input_digests"][k] for k in ("dataset", "rubric"))
    verdict = runner.gate(candidate, comparison, policy.get("thresholds", {}))
    return {"status": candidate["status"], "model": model, "candidate": candidate,
            "baseline_status": baseline["status"] if baseline else "missing", "baseline": baseline,
            "baseline_model": baseline_model, "comparison": comparison, "approved_contract": pinned,
            "gate": verdict if pinned else "blocked"}


def command(ctrl, action, project, request, suite):
    mutating = action == "eval-run"
    permission = "eval_run" if mutating else "status"
    runner.require(runner.identifier(suite), "invalid suite")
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
                   "promotion_authority": "none"}
        if state != "enabled":
            return {**summary, "status": state, "gate": "blocked" if required else gate_state}
        receipt = ctrl.state / f"{project}.{request}.eval.{suite}.json"
        revision = ctrl.source_revision(project, row, clean=True)
        inputs = snapshot(row["tree"], revision, suite, FILES)
        prior = snapshot(row["tree"], row["base"], suite, ("configuration", "observations"))
        binding = identity(project, row, revision, suite, policy, flags, inputs, prior)
        key = runner.digest(binding)
        if receipt.exists():
            previous = json.loads(receipt.read_text())
            if key == previous["run_id"]:
                return previous
            if not mutating:
                return {**summary, "status": "stale", "gate": "blocked", "previous_run_id": previous["run_id"]}
        if not mutating:
            return {**summary, "status": "pending", "gate": "blocked" if required or gate_state == "enabled" else gate_state}
        ctrl.begin_attempt(db, project, request, "eval_run", key, policy)
        db.commit()
        deadline = time.monotonic() + min(30, policy["limits"]["codex_seconds"]
                                         if "codex_seconds" in policy["limits"] else 30)

        def guard():
            current, _, _ = ctrl.policy(project, permission)
            runner.require(time.monotonic() < deadline, "evaluation timed out")
            runner.require(current == policy and ctrl.job_effective(db, project, request, permission)
                           ["features"] == flags, "evaluation controls changed or stopped")

        try:
            result = report(binding, inputs, prior, registered[suite], guard)
        except (ValueError, KeyError, TypeError, OverflowError, RecursionError) as exc:
            result = {"status": "blocked", "gate": "blocked", "reason": str(exc)[:256]}
        db.execute("begin immediate")
        guard()
        runner.require(ctrl.source_revision(project, row, clean=True) == revision, "candidate changed")
        if gate_state != "enabled":
            result["gate"] = "blocked" if required else gate_state
        evidence = {**summary, **binding, **result, "run_id": key}
        ctrl.save(receipt, evidence)
        return evidence
