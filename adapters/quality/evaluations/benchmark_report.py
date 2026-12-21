"""Paired analysis over independent cases. Repeated trials stay within their case."""

import math
import statistics as st
from collections import Counter, defaultdict

from . import runner


def scores(rows):
    return [
        int(r["status"] == "passed")
        for r in rows
        if r["execution"] == "observed" and r["status"] in {"passed", "failed"}
    ]


def intervals(values, low=0, high=1):
    if not values:
        return None
    radius = (high - low) * math.sqrt(math.log(40) / (2 * len(values)))
    mean = st.mean(values)
    return [max(low, mean - radius), min(high, mean + radius)]


def case_means(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row["case"]].append(row)
    return {k: st.mean(scores(v)) for k, v in groups.items() if len(scores(v)) == len(v)}


def summary(rows):
    values = scores(rows)
    cases = case_means(rows)
    measured = {}
    for key in (
        "ttft_ms",
        "latency_ms",
        "completion_ms",
        "input_tokens",
        "output_tokens",
        "reasoning_tokens",
        "tool_calls",
        "retries",
        "charged_usd",
        "estimated_usd",
        "simulated_usd",
    ):
        observed = [r["measurements"][key] for r in rows if r["measurements"].get(key) is not None]
        runner.require(
            all(type(v) in (float, int) and math.isfinite(v) and v >= 0 for v in observed),
            "invalid adapter metric",
        )
        measured[key] = {"coverage": len(observed), "mean": st.mean(observed) if observed else None}
        if key.endswith("_usd"):
            measured[key]["per_success"] = (
                sum(observed) / sum(values)
                if (len(observed) == len(values) == len(rows) and sum(values))
                else None
            )
    complete = len(values) == len(rows)
    return {
        "trials": len(rows),
        "graded": len(values),
        "cases": len({r["case"] for r in rows}),
        "outcomes": dict(Counter(r["status"] for r in rows)),
        "executions": dict(Counter(r["execution"] for r in rows)),
        "graded_outcomes": dict(Counter(r["status"] for r in rows if scores([r]))),
        "complete": complete,
        "mean_score": st.mean(values) if values else None,
        "median_score": st.median(values) if values else None,
        "pass_rate": st.mean(values) if values else None,
        "variance": st.variance(values) if len(values) > 1 else None,
        "case_mean_ci95": intervals(list(cases.values())) if complete else None,
        "critical_failures": sum(r["critical"] for r in rows),
        "critical_rate": sum(r["critical"] for r in rows) / len(values) if values else None,
        "metrics": measured,
    }


def paired(before, after):
    keys = lambda rows: {(r["case"], r["trial"]): r for r in rows}
    left, right = keys(before), keys(after)
    runner.require(
        left.keys() == right.keys() and len(left) == len(before) == len(after), "unpaired observations"
    )
    changes = [
        {
            "case": k[0],
            "trial": k[1],
            "before": r["status"],
            "after": right[k]["status"],
            "before_execution": r["execution"],
            "after_execution": right[k]["execution"],
        }
        for k, r in left.items()
        if (r["status"], r["execution"]) != (right[k]["status"], right[k]["execution"])
    ]
    answer = {
        "changes": changes,
        "outcome": "inconclusive",
        "effect": None,
        "ci95": None,
        "sign_p": None,
    }
    if any(len(scores(rows)) != len(rows) for rows in (before, after)):
        return answer
    a, b = case_means(before), case_means(after)
    differences = [b[k] - v for k, v in a.items()]
    pos = sum(v > 0 for v in differences)
    neg = sum(v < 0 for v in differences)
    n = pos + neg
    p = min(1, 2 * sum(math.comb(n, i) for i in range(min(pos, neg) + 1)) / 2**n)
    ci = intervals(differences, -1, 1)
    answer.update(effect=st.mean(differences), ci95=ci, sign_p=p, independent_units=len(a))
    if p < 0.05 and ci[0] > 0:
        answer["outcome"] = "higher"
    if p < 0.05 and ci[1] < 0:
        answer["outcome"] = "lower"
    return answer


def frontier(arms, metric):
    points = {}
    for name, info in arms.items():
        m = info["metrics"][metric]
        if info["complete"] and not info["critical_failures"] and m["coverage"] == info["trials"]:
            points[name] = (info["mean_score"], m["mean"])
    return sorted(
        k
        for k, (quality, cost) in points.items()
        if not any(q >= quality and c <= cost and (q > quality or c < cost) for q, c in points.values())
    )


def meets_constraints(arm, result, rules):
    runner.mapping(rules, {"locations", "min_cases", "min_score", "max_mean_ms", "max_estimated_usd"})
    if not result["complete"] or result["critical_failures"] or not result["outcomes"].get("passed"):
        return False
    if arm["location"] not in rules.get("locations", ["mock", "hosted", "local"]):
        return False
    if result["cases"] < rules.get("min_cases", 0) or result["mean_score"] < rules.get("min_score", 0):
        return False
    for key, metric in (("max_mean_ms", "latency_ms"), ("max_estimated_usd", "estimated_usd")):
        observed = result["metrics"][metric]
        if key in rules and (observed["coverage"] != result["trials"] or observed["mean"] > rules[key]):
            return False
    return True


def analyze(receipt, advice=None):
    roles = {}
    base = receipt["manifest"]["report"]["baseline"]
    synthetic = any(a["location"] == "mock" for a in receipt["manifest"]["arms"])
    for role in sorted({r["role"] for r in receipt["rows"]}):
        groups = defaultdict(list)
        for row in receipt["rows"]:
            if row["role"] == role:
                groups[row["arm"]].append(row)
        arms = {k: summary(rows) for k, rows in groups.items()}
        comparisons = {k: paired(groups[base], rows) for k, rows in groups.items() if k != base}
        rules = (advice or {}).get(role, {})
        eligible = sorted(
            a["id"] for a in receipt["manifest"]["arms"] if meets_constraints(a, arms[a["id"]], rules)
        )
        shortlist = [k for k in eligible if k == base or comparisons[k]["outcome"] == "higher"]
        roles[role] = {
            "arms": arms,
            "vs_baseline": comparisons,
            "eligible": eligible,
            "project_constraints": rules,
            "insufficient_comparative_evidence": [
                k for k in eligible if k != base and comparisons[k]["outcome"] == "inconclusive"
            ],
            "pareto": {
                k: frontier(arms, k)
                for k in ("charged_usd", "estimated_usd", "simulated_usd", "latency_ms")
            },
            "recommendation": {
                "status": "fixture-only" if synthetic else "advisory",
                "shortlist": shortlist,
                "winner": None,
            },
        }
    return roles


def markdown(receipt):
    m = receipt["manifest"]
    lines = [
        f"# {m['id']}",
        "",
        m["hypothesis"],
        "",
        f"Mode: {m['mode']} · Design: {m['design']} · Seed: {m['seed']} · Repetitions: {m['repetitions']}",
        f"Revision: {receipt['candidate_sha']} · Run: {receipt['run_id']}",
        "",
        "Datasets: "
        + ", ".join(f"{s} {v['version']} ({v['dataset_digest']})" for s, v in m["datasets"].items()),
        "",
        "| Arm | Provider / requested model | Reasoning | Architecture | Location |",
        "|---|---|---|---|---|",
    ]
    for a in m["arms"]:
        lines.append(
            f"| {a['id']} | {a['provider']} / {a['model']} | {a['reasoning']} | {a['architecture']} | {a['location']} |"
        )
    for role, group in receipt["analysis"].items():
        lines.extend(
            [
                "",
                f"## {role}",
                "",
                "| Arm | Graded / trials | Pass rate (95% case interval) | Critical | Mean ms | USD per success (charged / estimated / simulated) |",
                "|---|---:|---|---:|---:|---|",
            ]
        )
        for k, v in group["arms"].items():
            metrics = v["metrics"]
            costs = " / ".join(
                str(metrics[c]["per_success"]) if metrics[c]["per_success"] is not None else "unknown"
                for c in ("charged_usd", "estimated_usd", "simulated_usd")
            )
            lines.append(
                f"| {k} | {v['graded']} / {v['trials']} | {v['pass_rate']} {v['case_mean_ci95']} | {v['critical_failures']} | {metrics['latency_ms']['mean']} | {costs} |"
            )
        for k, p in group["vs_baseline"].items():
            lines.append(
                f"\n{k} versus baseline: {p['outcome']}, paired effect {p['effect']}, CI {p['ci95']}, sign-test p {p['sign_p']}."
            )
        rec = group["recommendation"]
        lines.append(f"\n{rec['status']} shortlist: {', '.join(rec['shortlist']) or 'none'}.")
        lines.append("\nPareto sets: " + ", ".join(k + "=" + str(v) for k, v in group["pareto"].items()))
    lines.extend(
        [
            "",
            "## Trials",
            "",
            "| Role / case | Trial | Arm | Status | Critical |",
            "|---|---:|---|---|---|",
        ]
    )
    for r in receipt["rows"]:
        lines.append(
            f"| {r['role']} / {r['case']} | {r['trial']} | {r['arm']} | {r['status']} | {r['critical']} |"
        )
    lines.extend(
        [
            "",
            "Intervals assume independent sampled cases. The two-sided sign test excludes ties. "
            "Comparisons are exploratory and unadjusted for multiplicity. Fixture data cannot rank deployed models.",
            *m["limitations"],
        ]
    )
    return "\n".join(lines) + "\n"
