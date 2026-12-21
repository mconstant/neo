"""Run, retain and inspect registered comparative experiments under Home policy."""

import copy
import json
import os
import sys
import tempfile
import time
from pathlib import Path

from . import benchmark_report as stats
from . import benchmark_view, experiment, job, runner

HERE = Path(__file__).resolve().parent
LIVE = {
    "openai-chat": ("openai", "codex", "hosted"),
    "anthropic-messages": ("anthropic", "claude", "hosted"),
    "loopback-chat": ("loopback", "hermes", "local"),
}


def load(tree, revision, suite):
    package = job.snapshot(tree, revision, suite, ("experiment", "mock"))
    m = package["experiment"]
    runner.require(m["id"] == suite and 1 <= len(m["datasets"]) <= 12, "invalid experiment registration")
    suites = {}
    for name in m["datasets"]:
        docs = job.snapshot(tree, revision, name, ("dataset", "rubric"))
        suites[name] = docs["dataset"], docs["rubric"]
    experiment.validate(m, suites)
    return m, suites, package.get("mock", {})


def package_id(m, suites, mock):
    return runner.digest([m, suites, mock])


def source_id():
    sources = [
        HERE / name
        for name in (
            "experiment.py",
            "runner.py",
            "job.py",
            "benchmark_job.py",
            "benchmark_report.py",
            "benchmark_provider.py",
            "benchmark_view.py",
            "benchmark_fixture.py",
        )
    ]
    sources.append(HERE.parents[1] / "codex/control.py")
    import hashlib

    return runner.digest([hashlib.sha256(p.read_bytes()).hexdigest() for p in sources])


def eligibility(arm, policy, principal, enrollment, live):
    if arm["location"] == "mock":
        if arm["provider"] != "mock" or arm["profile"] != "fixture":
            return "blocked", "invalid mock provider"
        return "observed", None
    if not live:
        return "blocked", "live execution was not selected"
    if "benchmark-live" not in policy["principals"].get(principal, []):
        return "blocked", "project lacks live benchmark grant"
    runtime = policy.get("runtime", {})
    name = arm["profile"]
    profile = runtime.get("profiles", {}).get(name)
    grant = enrollment.get("profiles", {}).get(name)
    if not profile or not grant or name not in runtime.get("grants", {}).get(principal, []):
        return "blocked", "profile lacks routing or disclosure grant"
    if (profile["model"], profile["provider"]) != (arm["model"], arm["provider"]) or grant.get(
        "data"
    ) != "synthetic":
        return "blocked", "model or disclosure scope differs"
    adapter = grant.get("adapter")
    if LIVE.get(adapter) != (arm["provider"], profile["host"], arm["location"]):
        return "unsupported", "unsupported adapter for the approved profile"
    if arm["reasoning"] not in grant["efforts"] or not arm["sampling"].keys() <= {
        "temperature",
        "top_p",
    }:
        return "unsupported", "unsupported reasoning or sampling controls"
    if arm["architecture"] not in {"single-turn", "plan-then-answer"}:
        return "unsupported", "architecture unavailable"
    return "observed", None


def mock_response(mock, arm, name, trial):
    profile = mock.get("arms", {}).get(arm["id"])
    if profile is None:
        return {"execution": "unavailable", "reason": "mock profile unavailable"}
    entries = profile.get("overrides", {}).get(name, mock["responses"].get(name, []))
    if not entries or (len(entries) != 1 and len(entries) < trial):
        return {"execution": "missing", "reason": "mock trial absent"}
    observation = copy.deepcopy(entries[0 if len(entries) == 1 else trial - 1])
    metrics = profile["measurements"]
    runner.require(
        not ({"charged_usd", "estimated_usd"} & metrics.keys()), "mock charges must be simulated"
    )
    return {
        "observation": observation,
        "execution": "observed",
        "measurements": dict(metrics),
        "billing": "simulated",
        "resolved_model": arm["model"],
    }


def run_live(
    ctrl,
    project,
    request,
    arm,
    data,
    grant,
    budget,
    seconds_left,
    guard,
    lock,
    record_request=lambda row: None,
):
    messages = [
        {
            "role": "system",
            "content": data["system"]
            + "\nReturn JSON with output and proposed calls. All tools are simulated.",
        },
        {"role": "user", "content": runner.canonical({k: v for k, v in data.items() if k != "system"})},
    ]
    steps = 2 if arm["architecture"] == "plan-then-answer" else 1
    metrics = {"retries": 0}
    start = time.monotonic()
    models = []
    requests = []

    def finish(result):
        rates = grant.get("estimated_usd_per_million")
        known = 0.0
        priced = 0
        for row in requests:
            usage = row["measurements"]
            if rates and all(usage.get(k) is not None for k in ("input_tokens", "output_tokens")):
                known += (
                    rates["input"] * usage["input_tokens"] + rates["output"] * usage["output_tokens"]
                ) / 1e6
                priced += 1
        metrics["completion_ms"] = round((time.monotonic() - start) * 1000, 3)
        metrics["tool_calls"] = 0
        for key in ("input_tokens", "output_tokens", "reasoning_tokens"):
            if any(row["measurements"].get(key) is None for row in requests):
                metrics[key] = None
        if priced and priced == len(requests):
            metrics["estimated_usd"] = known
        return {
            **result,
            "measurements": metrics,
            "requests": requests,
            "known_estimated_usd": known if priced else None,
            "billing": "api-estimate" if priced and priced == len(requests) else "unknown",
        }

    for step in range(steps):
        prompt = list(messages)
        if steps == 2 and step == 0:
            prompt.append({"role": "user", "content": "Draft a short plan for an independent solver."})
        if len(runner.canonical(prompt).encode()) > budget["max_input_bytes"]:
            return finish({"execution": "blocked", "reason": "input exceeds approved request limit"})
        guard()
        timeout = min(budget["trial_seconds"] - (time.monotonic() - start), seconds_left())
        if timeout <= 0:
            return finish({"execution": "blocked", "reason": "trial deadline reached"})
        payload = dict(
            adapter=grant["adapter"],
            model=arm["model"],
            reasoning=arm["reasoning"],
            sampling=arm["sampling"],
            messages=prompt,
            limit=budget["max_output_tokens"],
            seconds=timeout,
            port=grant.get("port"),
        )
        with (
            tempfile.TemporaryDirectory() as scratch,
            tempfile.TemporaryFile() as inp,
            tempfile.TemporaryFile() as out,
        ):
            inp.write(runner.canonical(payload).encode())
            inp.seek(0)
            record_request({"step": step + 1, "execution": "submitted", "usage": "unknown"})
            ctrl.supervise(
                project,
                request,
                "eval_run",
                [sys.executable, "-I", str(HERE / "benchmark_provider.py")],
                scratch,
                inp,
                out,
                timeout,
                job_lock=lock,
                authorized=lambda: guard() or True,
            )
            out.seek(0)
            answer = json.load(out)
        requests.append(
            {
                "execution": answer["execution"],
                "measurements": answer.get("measurements", {}),
                "resolved_model": answer.get("resolved_model", "unknown"),
            }
        )
        record_request({"step": step + 1, **requests[-1]})
        for key, v in answer.get("measurements", {}).items():
            if v is None or metrics.get(key, 0) is None:
                metrics[key] = None
            else:
                metrics[key] = metrics.get(key, 0) + v
        if answer["execution"] != "observed":
            return finish(answer)
        models.append(answer["resolved_model"])
        if step + 1 < steps:
            messages.append(
                {"role": "user", "content": "Proposed plan from a separate session: " + answer["text"]}
            )
    metrics["completion_ms"] = round((time.monotonic() - start) * 1000, 3)
    observation = {}
    try:
        output = json.loads(answer["text"], object_pairs_hook=job.unique_object)
        runner.mapping(output, {"output", "calls"}, {"output"})
        observation.update(output)
    except (ValueError, TypeError):
        return finish({"execution": "failed", "reason": "invalid structured response"})
    return finish(
        {
            "execution": "observed",
            "observation": observation,
            "resolved_model": models[-1] if len(set(models)) == 1 else "unknown",
            "model_version": answer["model_version"],
            "provider_fingerprint": answer["provider_fingerprint"],
        }
    )


def retained_receipt(db, path, project, request, suite, delivery):
    data = json.loads(path.read_bytes())
    runner.require(
        all(
            data.get(k) == v
            for k, v in (
                ("project", project),
                ("job", request),
                ("experiment", suite),
                ("delivery", delivery),
            )
        ),
        "archived receipt binding differs",
    )
    bound = db.execute(
        "select 1 from event where project=? and id=? and kind=? and detail=?",
        (project, request, "benchmark", data["run_id"]),
    ).fetchone()
    runner.require(bound, "unknown delivery reservation")
    if data.get("status") == "pending":
        header = {
            k: v
            for k, v in data.items()
            if k not in {"status", "routing_changes", "promotion_authority", "run_id", "request_log"}
        }
        finished = db.execute(
            "select 1 from event where project=? and id=? and kind=? and detail=?",
            (project, request, "benchmark-finalized", data["run_id"]),
        ).fetchone()
        current_format = db.execute(
            "select 1 from event where project=? and id=? and kind=? and detail=?",
            (project, request, "benchmark-reservation-v1", data["run_id"]),
        ).fetchone()
        runner.require(
            current_format
            and not finished
            and runner.digest(header) == data["run_id"]
            and data.get("promotion_authority") == "none"
            and data.get("routing_changes") == [],
            "invalid pending receipt",
        )
        return {
            k: data[k]
            for k in (
                "status",
                "run_id",
                "project",
                "job",
                "experiment",
                "delivery",
                "candidate_sha",
                "baseline_sha",
                "principal",
                "policy_digest",
                "adapter_digest",
            )
        }
    digest = data["receipt_digest"]
    runner.require(
        digest == runner.digest({k: v for k, v in data.items() if k != "receipt_digest"})
        and db.execute(
            "select 1 from event where project=? and id=? and kind=? and detail=?",
            (project, request, "benchmark-receipt", digest),
        ).fetchone(),
        "retained receipt differs from ledger",
    )
    if data["status"] in {"measured", "incomplete"}:
        benchmark_view.verify(data)
    return data


def private_packets(store, delivery, receipt, left, right):
    runner.require(runner.identifier(left) and runner.identifier(right), "select two arm IDs")
    packet, key = benchmark_view.blind(receipt, left, right, None)
    directory = store / "annotations"
    directory.mkdir(mode=0o700, exist_ok=True)
    destination = directory / runner.digest([receipt["run_id"], left, right])
    if not destination.exists():
        with tempfile.TemporaryDirectory(dir=directory) as scratch:
            outputs = Path(scratch) / "pair"
            outputs.mkdir(mode=0o700)
            for name, data in (("packet", packet), ("key", key)):
                with os.fdopen(
                    os.open(outputs / (name + ".json"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
                ) as f:
                    json.dump(data, f)
            outputs.rename(destination)
    return {
        "status": "prepared",
        "delivery": delivery,
        "packet": str(destination / "packet.json"),
        "key": str(destination / "key.json"),
        "routing_changes": [],
    }


def command(ctrl, action, project, request, suite, delivery, live=False, left=None, right=None):
    read_only = action in {"bench-history", "bench-report"}
    permission = "status" if read_only else "eval_run"
    ctrl.policy(project, permission)
    runner.require(runner.identifier(suite) and runner.identifier(request), "invalid experiment or job")
    store = ctrl.state / "benchmarks" / project / request / suite
    if action == "bench-history":
        return [
            {"delivery": p.stem, "status": json.loads(p.read_text())["status"]}
            for p in sorted(store.glob("*.json"))
        ]
    runner.require(runner.identifier(delivery), "provide a stable delivery ID")
    path = store / (delivery + ".json")
    with ctrl.lock(project, request) as lock, ctrl.db() as db:
        policy, _, _ = ctrl.policy(project, permission)
        row = db.execute("select * from job where project=? and id=?", (project, request)).fetchone()
        if read_only:
            ctrl.policy(project, "benchmark-evidence")
            archived = retained_receipt(db, path, project, request, suite, delivery)
            runner.require(
                archived["principal"] == ctrl.principal, "private receipt belongs to another operator"
            )
            same = (
                row
                and ctrl.source_revision(project, row, git_env=job.offline_git())
                == archived["candidate_sha"]
                and row["base"] == archived["baseline_sha"]
                and ctrl.job_effective(db, project, request, permission)["features"].get("eval_run")
                == "enabled"
                and runner.digest(policy) == archived["policy_digest"]
                and source_id() == archived["adapter_digest"]
            )
            return {**archived, "currentness": "current" if same else "stale"}
        runner.require(row and row["state"] not in {"completed", "allocating"}, "job unavailable")
        flags = ctrl.job_effective(db, project, request, permission)["features"]
        if flags.get("eval_run") != "enabled":
            return {"status": flags.get("eval_run", "disabled"), "routing_changes": []}
        if action == "bench-blind":
            ctrl.policy(project, "benchmark-annotate")
            registration = policy["settings"].get("benchmarks", {}).get(suite, {})
            runner.require(
                registration.get("blind_export") == "owner-local", "blind export not enrolled"
            )
            retained = retained_receipt(db, path, project, request, suite, delivery)
            runner.require(
                retained["principal"] == ctrl.principal, "private receipt belongs to another operator"
            )
            runner.require(
                retained.get("package_digest") == registration["package_digest"]
                and retained.get("policy_digest") == runner.digest(policy)
                and retained.get("adapter_digest") == source_id(),
                "annotation enrollment changed",
            )
            return private_packets(store, delivery, retained, left, right)
        if live:
            ctrl.policy(project, "benchmark-live")
        registration = policy["settings"].get("benchmarks", {}).get(suite)
        runner.require(registration, "experiment is not registered")
        sha = ctrl.source_revision(project, row, git_env=job.offline_git())
        m, suites, mock = load(row["tree"], sha, suite)
        package = package_id(m, suites, mock)
        runner.require(package == registration["package_digest"], "unapproved experiment package")
        budget = m["budget"]
        for k, v in budget.items():
            runner.require(v <= registration["limits"][k], "budget exceeds installed limit: " + k)
        count = sum(len(d["roles"]) for d in m["datasets"].values()) * m["repetitions"]
        runner.require(
            count * sum(2 if a["architecture"] == "plan-then-answer" else 1 for a in m["arms"])
            <= budget["calls"],
            "architecture exceeds request budget",
        )
        if live:
            # Reserve the complete worst-case schedule before constructing a provider request.
            # An operator supplies a conservative tariff and a provider-side spend cap.
            estimated = 0.0
            for arm in m["arms"]:
                if (
                    arm["location"] == "mock"
                    or eligibility(arm, policy, ctrl.principal, registration, live)[0] != "observed"
                ):
                    continue
                grant = registration["profiles"][arm["profile"]]
                rates = grant.get("estimated_usd_per_million")
                runner.require(
                    rates
                    and all(
                        type(rates[k]) in (int, float) and rates[k] >= 0 for k in ("input", "output")
                    ),
                    "approved price bound missing",
                )
                if arm["location"] == "hosted":
                    runner.require(
                        grant.get("provider_spend_cap_verified") is True,
                        "provider spending cap unverified",
                    )
                rounds = 2 if arm["architecture"] == "plan-then-answer" else 1
                estimated += (
                    rounds
                    * count
                    * (
                        (budget["max_input_bytes"] + 256) * rates["input"]
                        + budget["max_output_tokens"] * rates["output"]
                    )
                    / 1e6
                )
            runner.require(
                estimated <= registration.get("max_estimated_usd", 0), "estimated budget exceeded"
            )
        binding = {
            "project": project,
            "job": request,
            "experiment": suite,
            "delivery": delivery,
            "candidate_sha": sha,
            "baseline_sha": row["base"],
            "package_digest": package,
            "adapter_digest": source_id(),
            "policy_digest": runner.digest(policy),
            "live": live,
            "principal": ctrl.principal,
        }
        binding["provider_conditions"] = {
            arm["id"]: {
                **{
                    k: v
                    for k, v in registration.get("profiles", {}).get(arm["profile"], {}).items()
                    if k
                    in {
                        "adapter",
                        "efforts",
                        "data",
                        "estimated_usd_per_million",
                        "provider_spend_cap_verified",
                    }
                },
                "runtime_profile": policy.get("runtime", {}).get("profiles", {}).get(arm["profile"]),
                "availability": eligibility(arm, policy, ctrl.principal, registration, live)[0],
            }
            for arm in m["arms"]
        }
        key = runner.digest(binding)
        if path.exists():
            previous = retained_receipt(db, path, project, request, suite, delivery)
            runner.require(previous["run_id"] == key, "delivery already bound to different inputs")
            return previous
        end = time.monotonic() + budget["seconds"]

        def guard():
            runner.require(time.monotonic() < end, "experiment timed out")
            current, _, _ = ctrl.policy(project, permission)
            runner.require(
                current == policy
                and ctrl.job_effective(db, project, request, permission)["features"] == flags,
                "experiment stopped or policy changed",
            )

        request_log = {}

        def observe(arm, name, trial, data):
            def record_request(measurement):
                index = runner.canonical([arm["id"], name, trial, measurement["step"]])
                request_log[index] = measurement
                ctrl.save(path, {**receipt, "request_log": request_log})

            state, reason = eligibility(arm, policy, ctrl.principal, registration, live)
            if state != "observed":
                return {"execution": state, "reason": reason}
            if arm["location"] == "mock":
                return mock_response(mock, arm, name, trial)
            return run_live(
                ctrl,
                project,
                request,
                arm,
                data,
                registration["profiles"][arm["profile"]],
                budget,
                lambda: end - time.monotonic(),
                guard,
                lock,
                record_request,
            )

        receipt = {
            **binding,
            "run_id": key,
            "status": "pending",
            "routing_changes": [],
            "promotion_authority": "none",
        }
        store.mkdir(mode=0o700, parents=True, exist_ok=True)
        if live:
            reserved = db.execute(
                "select 1 from event where project=? and id=? and kind=? and detail=?",
                (project, request, "benchmark-live-reserved", suite),
            ).fetchone()
            runner.require(not reserved, "live experiment budget already reserved for this job")
            db.execute(
                "insert into event(project,id,kind,detail) values(?,?,?,?)",
                (project, request, "benchmark-live-reserved", suite),
            )
        db.execute(
            "insert into event(project,id,kind,detail) values(?,?,?,?)",
            (project, request, "benchmark-reservation-v1", key),
        )
        ctrl.begin_attempt(db, project, request, "benchmark", key, policy)
        db.commit()
        ctrl.save(path, receipt)
        try:
            result = experiment.execute(m, suites, observe, guard)
            analysis = stats.analyze(result, registration.get("advice"))
            db.execute("begin immediate")
            runner.require(
                ctrl.source_revision(project, row, git_env=job.offline_git()) == sha, "job changed"
            )
            guard()
            complete = all(a["complete"] for group in analysis.values() for a in group["arms"].values())
            receipt.update(result, analysis=analysis, status="measured" if complete else "incomplete")
        except (ValueError, OSError, KeyError, TypeError, RuntimeError) as exc:
            receipt.update(status="blocked", reason=str(exc)[:192], request_log=request_log)
        receipt = benchmark_view.seal(
            {**receipt, "blind_export": registration.get("blind_export", "disabled")}
        )
        db.execute(
            "insert into event(project,id,kind,detail) values(?,?,?,?)",
            (project, request, "benchmark-receipt", receipt["receipt_digest"]),
        )
        db.execute(
            "insert into event(project,id,kind,detail) values(?,?,?,?)",
            (project, request, "benchmark-finalized", receipt["run_id"]),
        )
        ctrl.save(path, receipt)
        return receipt
