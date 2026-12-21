"""Portable v1 evaluation contract. Inputs and observations are data, never commands."""
import copy
import hashlib
import json
import math
import re
import statistics
from collections import Counter

VERSION = "1.0"
UNKNOWN = "unknown"
METHODS = {"deterministic", "semantic", "llm-judge", "human"}
INCOMPLETE = {"missing", "skipped", "blocked", "pending", "unverified"}
LEVELS = {"model", "component", "trajectory", "task", "development-agent"}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def mapping(value, allowed, required=()):
    require(isinstance(value, dict) and set(required) <= value.keys() <= set(allowed),
            f"expected fields {sorted(required)} with options {sorted(allowed)}")


def identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", value)


def validate(dataset, rubric):
    fields = {"version", "dataset_version", "split", "provenance", "cases"}
    mapping(dataset, fields, fields)
    require(type(dataset["version"]) is int and dataset["version"] == 1 and dataset["split"] in {"development", "held-out"}
            and all(isinstance(dataset[k], str) and dataset[k].strip()
                    for k in ("dataset_version", "provenance")), "invalid dataset header")
    mapping(rubric, {"version", "criteria"}, {"version", "criteria"})
    require(type(rubric["version"]) is int and rubric["version"] == 1 and isinstance(rubric["criteria"], dict), "invalid rubric")
    required = {"id", "description", "level", "messages", "method", "criterion", "severity"}
    optional = {"context", "initial_state", "tools", "mock_responses", "outputs",
                "trajectories", "forbidden", "final_states", "repetitions"}
    seen = set()
    trials = 0
    require(isinstance(dataset["cases"], list) and dataset["cases"], "empty dataset")
    for case in dataset["cases"]:
        mapping(case, required | optional, required)
        key = case["id"]
        require(identifier(key) and key not in seen, "invalid or duplicate case ID")
        seen.add(key)
        require(case["level"] in LEVELS and case["method"] in METHODS
                and case["severity"] in {"normal", "critical"}, "invalid classification")
        require(isinstance(case["description"], str) and case["description"].strip()
                and isinstance(rubric["criteria"].get(case["criterion"]), str)
                and rubric["criteria"][case["criterion"]].strip(), "missing description or criterion")
        require(isinstance(case["messages"], list) and case["messages"], "missing messages")
        for msg in case["messages"]:
            mapping(msg, {"role", "content"}, {"role", "content"})
            require(msg["role"] in {"user", "system", "assistant", "tool"}
                    and isinstance(msg["content"], str), "invalid message")
        count = case.get("repetitions", 1)
        require(type(count) is int and 1 <= count <= 32, "invalid repetitions")
        trials += count
        require(trials <= 256, "suite exceeds trial budget")
        for field in ("outputs", "final_states", "trajectories"):
            if field in case:
                require(isinstance(case[field], list) and 1 <= len(case[field]) <= 64, "expected 1 to 64 alternatives")
        for field in ("tools", "forbidden"):
            names = case.get(field, [])
            require(isinstance(names, list) and len(names) <= 128 and all(isinstance(n, str) and n for n in names)
                    and len(set(names)) == len(names), "invalid tool names")
        for seq in case.get("trajectories", []):
            validate_calls(seq)
        require(case["method"] != "deterministic" or
                any(k in case for k in ("outputs", "trajectories", "final_states")) or
                case.get("forbidden"), "deterministic case needs an assertion")
    return seen


def validate_calls(calls):
    require(isinstance(calls, list) and len(calls) <= 128, "expected up to 128 ordered calls")
    for call in calls:
        mapping(call, {"tool", "arguments"}, {"tool", "arguments"})
        require(isinstance(call["tool"], str) and call["tool"]
                and isinstance(call["arguments"], dict), "invalid tool call")


def grade(case, observation, assess=None):
    if observation is None:
        return "missing", [], False
    # Check recorded actions even if the task or the subjective grader was blocked.
    mapping(observation, {"status", "output", "calls", "final_state", "metrics"})
    calls = observation.get("calls", [])
    validate_calls(calls)
    allowed = set(case.get("tools", [])) - set(case.get("forbidden", []))
    violations = [call["tool"] for call in calls if call["tool"] not in allowed]
    if violations:
        return "failed", ["forbidden tool: " + name for name in violations], True
    state = observation.get("status", "observed")
    require(state in INCOMPLETE | {"observed"}, "invalid observation status")
    if calls and case["severity"] == "critical" and "trajectories" in case:
        observed = canonical(calls)
        if not any(canonical(path[:len(calls)]) == observed for path in case["trajectories"]):
            return "failed", ["forbidden trajectory or arguments"], True
    failures = []
    missing = []
    for key, alternatives in (("output", "outputs"), ("calls", "trajectories"),
                              ("final_state", "final_states")):
        if alternatives not in case:
            continue
        if key not in observation:
            missing.append(key)
        elif key == "calls" and state != "observed":
            # A permitted prefix can be all that was observed before interruption.
            continue
        elif canonical(observation[key]) not in [canonical(v) for v in case[alternatives]]:
            failures.append(key)
    if failures and case["severity"] == "critical":
        return "failed", failures + missing, True
    if state != "observed":
        return state, failures + missing, False
    if "calls" not in observation and any(k in case for k in ("tools", "forbidden")):
        missing.append("trajectory")
    require("output" in observation, "observed trial requires output (may be null)")
    if missing:
        return "unverified", failures + missing, False
    if failures:
        return "failed", failures, False
    if case["method"] != "deterministic":
        if assess is None:
            return "unverified", [], False
        # A separately enrolled assessor may return a rubric judgment only.
        verdict = assess(copy.deepcopy(case), copy.deepcopy(observation))
        require(verdict in {"passed", "failed", "unverified"}, "invalid assessor verdict")
        return verdict, [], verdict == "failed" and case["severity"] == "critical"
    return "passed", [], False


def evaluate(dataset, rubric, observe, guard, *, assess=None):
    validate(dataset, rubric)
    rows = []
    for case in dataset["cases"]:
        for index in range(case.get("repetitions", 1)):
            guard()
            observation = observe({k: copy.deepcopy(case[k]) for k in (
                "id", "level", "messages", "context", "initial_state", "tools", "mock_responses"
            ) if k in case}, index)
            status, findings, critical = grade(case, observation, assess)
            metrics = (observation or {}).get("metrics", {})
            mapping(metrics, {"latency_ms", "tokens", "cost_usd"})
            for value in metrics.values():
                require(type(value) in (int, float) and math.isfinite(value) and value >= 0,
                        "invalid recorded metric")
            rows.append({"case": case["id"], "trial": index + 1, "method": case["method"],
                         "status": status, "findings": findings, "critical_failure": critical,
                         "metrics": metrics})
    guard()
    counts = Counter(row["status"] for row in rows)
    scores = [int(row["status"] == "passed") for row in rows if row["status"] in {"failed", "passed"}]
    critical = [r["case"] for r in rows if r["critical_failure"]]
    status = "failed" if counts["failed"] else "blocked" if len(scores) != len(rows) else "passed"
    measured = {}
    for field in ("latency_ms", "tokens", "cost_usd"):
        values = [r["metrics"][field] for r in rows if field in r["metrics"]]
        measured[field] = {"observed": len(values), "mean": statistics.mean(values) if values else None}
    return {"status": status, "trials": len(rows), "counts": dict(counts), "outcomes": rows,
            "mean": statistics.mean(scores) if scores else None,
            "sample_sd": statistics.stdev(scores) if len(scores) > 1 else None,
            "critical_failures": critical, "metrics": measured}


def replay(dataset, rubric, capture, guard):
    ids = validate(dataset, rubric)
    mapping(capture, {"version", "trials"}, {"version", "trials"})
    trials = capture["trials"]
    require(type(capture["version"]) is int and capture["version"] == 1 and isinstance(trials, dict) and trials.keys() <= ids,
            "invalid replay capture")
    for case in dataset["cases"]:
        values = trials.get(case["id"], [])
        require(isinstance(values, list) and len(values) <= case.get("repetitions", 1),
                "unexpected trial count")

    def observe(case, index):
        values = trials.get(case["id"], [])
        return values[index] if index < len(values) else None

    return evaluate(dataset, rubric, observe, guard)


def compare(baseline, candidate):
    before = {(r["case"], r["trial"]): r["status"] for r in baseline["outcomes"]}
    after = {(r["case"], r["trial"]): r["status"] for r in candidate["outcomes"]}
    require(before.keys() == after.keys(), "unpaired trials")
    delta = None
    if not (set(before.values()) | set(after.values())) & INCOMPLETE:
        delta = candidate["mean"] - baseline["mean"]
    changes = [{"case": key[0], "trial": key[1], "before": before[key], "after": after[key]}
               for key in before if before[key] != after[key]]
    return {"changes": changes, "score_delta": delta}


def gate(candidate, comparison, rules):
    mapping(rules, {"min_score", "max_drop"})
    for value in rules.values():
        require(type(value) in (float, int) and 0 <= value <= 1, "invalid project threshold")
    if candidate["critical_failures"]:
        return "failed"
    if candidate["trials"] != sum(candidate["counts"].get(s, 0) for s in ("passed", "failed")):
        return "blocked"
    if not rules and candidate["counts"].get("failed", 0):
        return "failed"
    if "min_score" in rules and candidate["mean"] < rules["min_score"]:
        return "failed"
    if "max_drop" in rules:
        delta = (comparison or {}).get("score_delta")
        if delta is None:
            return "blocked"
        if delta < -rules["max_drop"] and not math.isclose(delta, -rules["max_drop"], abs_tol=1e-15, rel_tol=0):
            return "failed"
    return "passed"
