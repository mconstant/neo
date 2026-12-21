"""Render retained private experiment receipts and prepare identity-blind paired grading."""

import argparse
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from evaluations import benchmark_report, runner


def seal(receipt):
    return {**receipt, "receipt_digest": runner.digest(receipt)}


def verify(receipt):
    runner.require(
        receipt.get("receipt_digest")
        == runner.digest(
            {k: v for k, v in receipt.items() if k not in {"receipt_digest", "currentness"}}
        ),
        "receipt digest mismatch",
    )
    m = receipt["manifest"]
    runner.require(runner.digest(m) == receipt["manifest_digest"], "manifest digest mismatch")
    expected = {
        (arm["id"], suite + "/" + case, role, i)
        for arm in m["arms"]
        for suite, spec in m["datasets"].items()
        for case, role in spec["roles"].items()
        for i in range(1, m["repetitions"] + 1)
    }
    rows = receipt["rows"]
    actual = {(r["arm"], r["case"], r["role"], r["trial"]) for r in rows}
    runner.require(
        actual == expected and len(actual) == len(rows), "missing, duplicated or unexpected trial"
    )
    runner.require(
        all(runner.digest(r["observation"]) == r["output_digest"] for r in rows),
        "output digest mismatch",
    )

    constraints = {
        role: group.get("project_constraints", {}) for role, group in receipt["analysis"].items()
    }
    runner.require(
        receipt["analysis"] == benchmark_report.analyze(receipt, constraints),
        "derived analysis disagrees with trial rows",
    )


def history(old, new, left, right):
    verify(old)
    verify(new)
    a, b = old["manifest"], new["manifest"]
    runner.require(
        old["status"] == new["status"] == "measured"
        and old["project"] == new["project"]
        and old["live"] == new["live"],
        "incompatible projects or execution modes",
    )
    for k in ("mode", "datasets", "environment", "repetitions", "budget", "seed"):
        runner.require(a[k] == b[k], "incompatible historical " + k)
    runner.require(
        old["grader_version"] == new["grader_version"]
        and old["adapter_digest"] == new["adapter_digest"],
        "regrade both runs with identical adapters",
    )
    arms = [next((x for x in m["arms"] if x["id"] == name), None) for m, name in ((a, left), (b, right))]
    runner.require(all(arms), "unknown historical arm")
    runner.require(
        (arms[0]["location"] == "mock") == (arms[1]["location"] == "mock"),
        "cannot compare mock and live",
    )
    changes = {k: [arms[0][k], arms[1][k]] for k in arms[0] if k != "id" and arms[0][k] != arms[1][k]}
    dimensions = set(changes)
    for key, group in (("prompt", "prompts"), ("skills", "skills"), ("tools", "tools")):
        selected = [
            [m["assets"][group][name] for name in ([arm[key]] if key == "prompt" else arm[key])]
            for m, arm in zip((a, b), arms)
        ]
        if selected[0] != selected[1]:
            dimensions.add(key)
    runner.require(dimensions <= set(b["vary"]), "historical inputs differ outside declared factors")
    profile_difference = old.get("policy_digest") != new.get("policy_digest") or "profile" in changes
    provenance = [
        sorted(
            {
                (r["resolved_model"], r["model_version"], r["provider_fingerprint"])
                for r in receipt["rows"]
                if r["arm"] == name
            }
        )
        for receipt, name in ((old, left), (new, right))
    ]
    confounded = (
        any(len(identities) != 1 for identities in provenance)
        or old.get("policy_digest") != new.get("policy_digest")
        or (provenance[0] != provenance[1] and "model" not in dimensions)
    )
    return {
        "interpretation": "descriptive-confounded" if confounded else "paired",
        "identity_provenance": provenance,
        "baseline_run": old["run_id"],
        "candidate_run": new["run_id"],
        "baseline_sha": old["candidate_sha"],
        "candidate_sha": new["candidate_sha"],
        "changed_configuration": changes,
        "profile_or_policy_changed": profile_difference,
        "changed_dimensions": sorted(dimensions),
        "provider_reported_models": [
            sorted({r["resolved_model"] for r in receipt["rows"] if r["arm"] == name})
            for receipt, name in ((old, left), (new, right))
        ],
        "asset_digests": [runner.digest(m["assets"]) for m in (a, b)],
        "roles": {
            role: benchmark_report.paired(
                [r for r in old["rows"] if r["arm"] == left and r["role"] == role],
                [r for r in new["rows"] if r["arm"] == right and r["role"] == role],
            )
            for role in sorted({r["role"] for r in new["rows"]})
        },
        "routing_changes": [],
    }


def blind(receipt, left, right, seed):
    runner.require(left != right, "select two distinct arms")
    verify(receipt)
    rng = random.SystemRandom() if seed is None else random.Random(seed)
    a = {(r["case"], r["trial"]): r for r in receipt["rows"] if r["arm"] == left}
    b = {(r["case"], r["trial"]): r for r in receipt["rows"] if r["arm"] == right}
    runner.require(a and a.keys() == b.keys(), "unpaired judge inputs")
    packet, key = [], {}
    for k in sorted(a):
        if a[k]["execution"] != "observed" or b[k]["execution"] != "observed":
            continue
        if any(
            not isinstance(row["observation"], dict) or "output" not in row["observation"]
            for row in (a[k], b[k])
        ):
            continue
        order = [a[k], b[k]]
        rng.shuffle(order)
        for pair in (order, order[::-1]):
            token = "%032x" % rng.getrandbits(128)
            answers = [row["observation"]["output"] for row in pair]
            prompt = receipt["grading_inputs"][k[0]]
            packet.append(
                {
                    "item": token,
                    "messages": prompt["messages"],
                    "rubric": prompt["rubric"],
                    "answers": answers,
                }
            )
            key[token] = {
                "pair": list(k),
                "arms": [r["arm"] for r in pair],
                "models": [r["resolved_model"] for r in pair],
                "lengths": [len(runner.canonical(text)) for text in answers],
            }
    rng.shuffle(packet)
    return packet, key


def calibration(key, annotations):
    # Annotations contain independent judge ID, reported model, blind item, A/B/tie and optional human pick.
    groups = {}
    seen = set()
    for row in annotations:
        item, judge, pick = row["item"], row["judge"], row["pick"]
        runner.require(
            item in key and (judge, item) not in seen and pick in {"A", "B", "tie"}, "invalid rating"
        )
        seen.add((judge, item))
        trial = key[item]
        counts = groups.setdefault(
            judge,
            {
                "ratings": 0,
                "ties": 0,
                "first": 0,
                "longer": 0,
                "unequal_length_choices": 0,
                "self": 0,
                "self_comparisons": 0,
                "human_matches": 0,
                "human_ratings": 0,
                "paired_choices": {},
            },
        )
        counts["ratings"] += 1
        if pick == "tie":
            counts["ties"] += 1
            chosen = "tie"
        else:
            i = 0 if pick == "A" else 1
            chosen = trial["arms"][i]
            counts["first"] += int(i == 0)
            if trial["lengths"][0] != trial["lengths"][1]:
                counts["unequal_length_choices"] += 1
                counts["longer"] += int(trial["lengths"][i] > trial["lengths"][1 - i])
            model = row.get("model")
            if model and model != "unknown" and trial["models"].count(model) == 1:
                counts["self_comparisons"] += 1
                counts["self"] += int(trial["models"][i] == model)
        if "human_pick" in row:
            runner.require(row["human_pick"] in {"A", "B", "tie"}, "invalid human reference")
            counts["human_ratings"] += 1
            counts["human_matches"] += int(row["human_pick"] == pick)
        counts["paired_choices"].setdefault(tuple(trial["pair"]), []).append(chosen)
    for counts in groups.values():
        pairs = [v for v in counts.pop("paired_choices").values() if len(v) == 2]
        counts["order_swaps"] = len(pairs)
        counts["order_disagreements"] = sum(v[0] != v[1] for v in pairs)
        counts["unrated_items"] = len(key) - counts["ratings"]
    return groups


def trace(receipt):
    verify(receipt)
    return [
        {
            "run_id": receipt["run_id"],
            "revision": receipt["candidate_sha"],
            "manifest_digest": receipt["manifest_digest"],
            **{
                k: r[k]
                for k in ("role", "case", "trial", "arm", "status", "input_digest", "resolved_model")
            },
        }
        for r in receipt["rows"]
    ]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("action", choices=["markdown", "compare", "calibrate", "trace"])
    ap.add_argument("receipt", type=Path)
    ap.add_argument("--baseline", type=Path)
    ap.add_argument("--left")
    ap.add_argument("--right")
    ap.add_argument("--key", type=Path)
    ap.add_argument("--annotations", type=Path)
    args = ap.parse_args()
    receipt = json.loads(args.receipt.read_bytes())
    verify(receipt)
    if args.action == "markdown":
        print(benchmark_report.markdown(receipt))
        return
    if args.action == "compare":
        out = history(json.loads(args.baseline.read_bytes()), receipt, args.left, args.right)
    elif args.action == "calibrate":
        out = calibration(json.loads(args.key.read_bytes()), json.loads(args.annotations.read_bytes()))
    else:
        out = trace(receipt)
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
