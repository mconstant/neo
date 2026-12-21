"""Run, retain and inspect registered comparative experiments under Home policy."""

import copy
import json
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


def run_live(ctrl, project, request, arm, data, grant, budget, seconds_left, guard, lock):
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
    for step in range(steps):
        prompt = list(messages)
        if steps == 2 and step == 0:
            prompt.append({"role": "user", "content": "Draft a short plan for an independent solver."})
        if len(runner.canonical(prompt).encode()) > budget["max_input_bytes"]:
            return {"execution": "blocked", "reason": "input exceeds approved request limit"}
        guard()
        timeout = min(budget["trial_seconds"] - (time.monotonic() - start), seconds_left())
        if timeout <= 0:
            return {"execution": "blocked", "reason": "trial deadline reached"}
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
        if answer["execution"] != "observed":
            return answer
        models.append(answer["resolved_model"])
        for key, v in answer["measurements"].items():
            if v is None or metrics.get(key, 0) is None:
                metrics[key] = None
            else:
                metrics[key] = metrics.get(key, 0) + v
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
        return {"execution": "failed", "reason": "invalid structured response", "measurements": metrics}
    # Model proposals may be inspected. External final state needs a separate observer.
    metrics["tool_calls"] = 0
    rates = grant.get("estimated_usd_per_million")
    if rates and all(metrics.get(k) is not None for k in ("input_tokens", "output_tokens")):
        metrics["estimated_usd"] = (
            rates["input"] * metrics["input_tokens"] + rates["output"] * metrics["output_tokens"]
        ) / 1e6
    return {
        "execution": "observed",
        "observation": observation,
        "resolved_model": models[-1] if len(set(models)) == 1 else "unknown",
        "model_version": answer["model_version"],
        "provider_fingerprint": answer["provider_fingerprint"],
        "measurements": metrics,
        "billing": "api-estimate" if rates else "unknown",
    }


def command(ctrl, action, project, request, suite, delivery, live=False):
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
            archived = json.loads(path.read_bytes())
            same = (
                row
                and ctrl.source_revision(project, row, git_env=job.offline_git())
                == archived["candidate_sha"]
                and runner.digest(policy) == archived["policy_digest"]
                and source_id() == archived["adapter_digest"]
            )
            return {**archived, "currentness": "current" if same else "stale"}
        runner.require(row and row["state"] not in {"completed", "allocating"}, "job unavailable")
        flags = ctrl.job_effective(db, project, request, permission)["features"]
        if flags.get("eval_run") != "enabled":
            return {"status": flags.get("eval_run", "disabled"), "routing_changes": []}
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
            previous = json.loads(path.read_bytes())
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

        def observe(arm, name, trial, data):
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
            receipt.update(status="blocked", reason=str(exc)[:192])
        receipt = benchmark_view.seal(
            {**receipt, "blind_export": registration.get("blind_export", "disabled")}
        )
        ctrl.save(path, receipt)
        return receipt
