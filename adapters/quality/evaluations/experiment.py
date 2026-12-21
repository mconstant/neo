"""Versioned comparative experiments built on the v1 case contract and grader."""

import copy
import datetime as dt
import random
import time

from . import runner

VERSION = "1.0"
DIMENSIONS = {
    "provider",
    "model",
    "reasoning",
    "sampling",
    "prompt",
    "skills",
    "tools",
    "architecture",
    "location",
    "role",
}
INPUT_FIELDS = ("id", "messages", "context", "initial_state", "tools", "mock_responses")


def utc():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def integer(value, low, high):
    return type(value) is int and low <= value <= high


def validate(manifest, suites):
    fields = {
        "version",
        "id",
        "hypothesis",
        "mode",
        "design",
        "vary",
        "seed",
        "repetitions",
        "datasets",
        "arms",
        "assets",
        "environment",
        "budget",
        "limitations",
        "report",
    }
    runner.mapping(manifest, fields, fields)
    runner.require(
        type(manifest["version"]) is int
        and manifest["version"] == 1
        and runner.identifier(manifest["id"])
        and manifest["hypothesis"],
        "invalid experiment header",
    )
    runner.require(
        manifest["mode"] in {"controlled", "native"}
        and manifest["design"] in {"single-factor", "multifactor"},
        "invalid comparison design",
    )
    runner.require(
        integer(manifest["seed"], 0, 2**32 - 1) and integer(manifest["repetitions"], 2, 32),
        "invalid random seed or repetitions",
    )
    arms = manifest["arms"]
    runner.require(isinstance(arms, list) and 2 <= len(arms) <= 8, "expected 2..8 arms")
    for arm in arms:
        runner.mapping(arm, DIMENSIONS | {"id", "profile"}, DIMENSIONS | {"id", "profile"})
        runner.require(
            runner.identifier(arm["id"])
            and isinstance(arm["sampling"], dict)
            and arm["location"] in {"mock", "local", "hosted"}
            and all(
                isinstance(arm[k], str) and arm[k]
                for k in ("model", "provider", "architecture", "role", "profile", "prompt")
            )
            and (arm["reasoning"] is None or isinstance(arm["reasoning"], str)),
            "invalid arm",
        )
        assets = manifest["assets"]
        runner.mapping(assets, {"prompts", "skills", "tools"}, {"prompts", "skills", "tools"})
        runner.require(
            arm["prompt"] in assets["prompts"] and isinstance(assets["prompts"][arm["prompt"]], str),
            "unknown prompt",
        )
        for field in ("skills", "tools"):
            names = arm[field]
            runner.require(
                isinstance(names, list)
                and len(set(names)) == len(names) <= 64
                and set(names) <= assets[field].keys(),
                "unknown or repeated asset",
            )
        for skill in arm["skills"]:
            rule = assets["skills"][skill]
            runner.mapping(rule, {"version", "text"}, {"version", "text"})
            runner.require(all(isinstance(v, str) and v for v in rule.values()), "invalid skill")
        runner.require(
            all(isinstance(assets["tools"][k], dict) for k in arm["tools"]), "invalid tool schema"
        )
    runner.require(len({a["id"] for a in arms}) == len(arms), "duplicate arm")
    runner.require(
        len({a["location"] == "mock" for a in arms}) == 1, "separate simulated and inference experiments"
    )
    varied = {k for k in DIMENSIONS | {"profile"} if len({runner.canonical(a[k]) for a in arms}) > 1}
    runner.require(
        varied
        and varied == set(manifest["vary"])
        and (len(varied) == 1) == (manifest["design"] == "single-factor"),
        "undeclared or confounded factors",
    )
    runner.require(
        isinstance(manifest["limitations"], list)
        and (manifest["mode"] != "native" or manifest["limitations"]),
        "record native differences",
    )
    runner.mapping(manifest["report"], {"baseline", "confidence"}, {"baseline", "confidence"})
    runner.require(
        manifest["report"]["baseline"] in {a["id"] for a in arms}
        and manifest["report"]["confidence"] == 0.95,
        "unsupported reporting specification",
    )
    runner.require(isinstance(manifest["environment"], dict), "expected a common initial environment")
    cases = {}
    runner.require(set(suites) == set(manifest["datasets"]) and suites, "dataset registration mismatch")
    for name, spec in manifest["datasets"].items():
        runner.mapping(
            spec,
            {"version", "dataset_digest", "rubric_digest", "roles"},
            {"version", "dataset_digest", "rubric_digest", "roles"},
        )
        dataset, rubric = suites[name]
        ids = runner.validate(dataset, rubric)
        runner.require(
            spec["version"] == dataset["dataset_version"]
            and spec["dataset_digest"] == runner.digest(dataset)
            and spec["rubric_digest"] == runner.digest(rubric),
            "dataset or rubric changed",
        )
        runner.require(spec["roles"] and spec["roles"].keys() <= ids, "invalid case selection")
        for case in dataset["cases"]:
            if case["id"] in spec["roles"]:
                role = spec["roles"][case["id"]]
                runner.require(runner.identifier(role), "invalid benchmark role")
                cases[name + "/" + case["id"]] = (role, case)
    budget = manifest["budget"]
    limits = {
        "calls": (1, 1024),
        "seconds": (1, 300),
        "trial_seconds": (1, 90),
        "concurrency": (1, 8),
        "max_output_tokens": (1, 8192),
        "max_input_bytes": (128, 65536),
    }
    runner.mapping(budget, limits, limits)
    runner.require(
        all(integer(budget[k], *interval) for k, interval in limits.items()), "invalid resource budget"
    )
    runner.require(
        len(cases)
        * sum(2 if a["architecture"] == "plan-then-answer" else 1 for a in arms)
        * manifest["repetitions"]
        <= budget["calls"],
        "call budget insufficient",
    )
    return cases


def stimulus(manifest, arm, case, role):
    assets = manifest["assets"]
    allowed = sorted(set(case.get("tools", [])).intersection(arm["tools"]))
    inputs = {k: copy.deepcopy(case[k]) for k in INPUT_FIELDS if k in case}
    if "tools" in inputs:
        inputs["tools"] = allowed
    if "mock_responses" in inputs:
        runner.require(
            isinstance(inputs["mock_responses"], dict), "mock responses must be keyed by tool"
        )
        inputs["mock_responses"] = {k: v for k, v in inputs["mock_responses"].items() if k in allowed}
    return {
        "input": inputs,
        "system": assets["prompts"][arm["prompt"]],
        "skills": [{"name": k, **copy.deepcopy(assets["skills"][k])} for k in arm["skills"]],
        "tool_schemas": {k: copy.deepcopy(assets["tools"][k]) for k in allowed},
        "environment": copy.deepcopy(manifest["environment"]),
        "role": role if arm["role"] == "case-role" else arm["role"],
        "architecture": arm["architecture"],
    }


def execute(manifest, suites, observe, guard, now=utc):
    cases = validate(manifest, suites)
    rng = random.Random(manifest["seed"])
    blocks = [(name, i) for name in sorted(cases) for i in range(1, manifest["repetitions"] + 1)]
    rng.shuffle(blocks)
    started = now()
    budget = manifest["budget"]
    deadline = time.monotonic() + budget["seconds"]
    rows = []
    for name, repetition in blocks:
        role, case = cases[name]
        order = list(manifest["arms"])
        rng.shuffle(order)
        for arm in order:
            guard()
            data = stimulus(manifest, arm, case, role)
            input_digest = runner.digest(data)
            toolset = list(data["tool_schemas"])
            at = now()
            trial_start = time.monotonic()
            if (
                trial_start >= deadline
                or len(runner.canonical(data).encode()) > budget["max_input_bytes"]
            ):
                result = {"execution": "blocked", "reason": "time or input budget exceeded"}
            else:
                result = observe(arm, name, repetition, data)
                finish = time.monotonic()
                tokens = result.get("measurements", {}).get("output_tokens")
                steps = 2 if arm["architecture"] == "plan-then-answer" else 1
                if (
                    finish > deadline
                    or finish - trial_start > budget["trial_seconds"]
                    or (tokens is not None and tokens > steps * budget["max_output_tokens"])
                ):
                    result = {
                        **result,
                        "execution": "blocked",
                        "reason": "time or output budget exceeded",
                    }
            state = result["execution"]
            runner.require(
                state in {"observed", "unavailable", "unsupported", "blocked", "failed", "missing"},
                "invalid adapter execution state",
            )
            status, findings, critical = state, [], False
            if state == "observed":
                try:
                    status, findings, critical = runner.grade(
                        {**case, **({"tools": toolset} if "tools" in case else {})},
                        result["observation"],
                    )
                except (KeyError, TypeError, ValueError):
                    status, findings, critical = (
                        "failed",
                        ["invalid structured response"],
                        case["severity"] == "critical",
                    )
            rows.append(
                {
                    "arm": arm["id"],
                    "role": role,
                    "case": name,
                    "trial": repetition,
                    "position": len(rows) + 1,
                    "started": at,
                    "ended": now(),
                    "input_digest": input_digest,
                    "output_digest": runner.digest(result.get("observation")),
                    "observation": result.get("observation"),
                    "execution": state,
                    "observation_scope": "fixture replay"
                    if arm["location"] == "mock"
                    else "model output and proposed actions",
                    "status": status,
                    "critical": critical,
                    "findings": findings,
                    "grader": case["method"],
                    "resolved_model": result.get("resolved_model", "unknown"),
                    "model_version": result.get("model_version", "unknown"),
                    "provider_fingerprint": result.get("provider_fingerprint", "unknown"),
                    "measurements": result.get("measurements", {}),
                    "billing": result.get("billing", "unknown"),
                    "provider_requests": result.get("requests", []),
                    "known_estimated_usd": result.get("known_estimated_usd"),
                    "reason": result.get("reason"),
                }
            )
    guard()
    grading_inputs = {
        name: {
            "messages": case["messages"],
            "rubric": suites[name.split("/")[0]][1]["criteria"][case["criterion"]],
        }
        for name, (_, case) in cases.items()
    }
    return {
        "version": 1,
        "grading_inputs": grading_inputs,
        "runner_version": VERSION,
        "grader_version": runner.VERSION,
        "started": started,
        "ended": now(),
        "manifest": manifest,
        "manifest_digest": runner.digest(manifest),
        "asset_digests": {
            group: {k: runner.digest(v) for k, v in values.items()}
            for group, values in manifest["assets"].items()
        },
        "effective_concurrency": 1,
        "rows": rows,
        "promotion_authority": "none",
        "routing_changes": [],
    }
