"""Contract tests require only the Phase 1 grader and synthetic JSON."""

import copy
import json
import unittest

from test_runner import HERE
from evaluations import benchmark_report as stats, benchmark_view as view, experiment


class Contracts(unittest.TestCase):
    def setUp(self):
        root = HERE.parents[2] / "evaluations"

        def read(suite, name):
            return json.loads((root / suite / (name + ".json")).read_bytes())

        self.m = read("dispatcher-comparison", "experiment")
        self.ds = {"dispatcher": (read("dispatcher", "dataset"), read("dispatcher", "rubric"))}
        self.mock = read("dispatcher-comparison", "mock")

    def measure(self, observer=None):
        def observe(arm, name, index, data):
            return {"execution": "observed", "observation": self.mock["responses"][name][0]}

        result = experiment.execute(self.m, self.ds, observer or observe, lambda: None)
        return view.seal(
            {
                **result,
                "status": "measured",
                "project": "test",
                "live": False,
                "candidate_sha": "a" * 40,
                "run_id": "test",
                "adapter_digest": "b" * 64,
                "analysis": stats.analyze(result),
                "blind_export": "owner-local",
            }
        )

    def test_reject_undeclared_profile_and_cap(self):
        self.m["arms"][0]["profile"] = "another"
        with self.assertRaisesRegex(ValueError, "confounded"):
            self.measure()
        self.m.update(design="multifactor", vary=["model", "profile"])

        def overspend(*args):
            return {
                "execution": "observed",
                "observation": {"output": None},
                "measurements": {"output_tokens": 900},
            }

        receipt = self.measure(overspend)
        self.assertTrue(all(r["execution"] == "blocked" for r in receipt["rows"]))
        self.assertEqual(receipt["analysis"]["dispatcher"]["recommendation"]["shortlist"], [])

    def test_tampering_and_incomplete_pair(self):
        complete = self.measure()
        broken = copy.deepcopy(complete)
        broken["rows"].pop()
        with self.assertRaisesRegex(ValueError, "digest"):
            view.history(complete, broken, "reference", "challenger")
        del broken["receipt_digest"]
        broken = view.seal(broken)
        with self.assertRaisesRegex(ValueError, "trial"):
            view.history(broken, broken, "reference", "challenger")
        self.assertEqual(
            view.history(complete, complete, "reference", "challenger")["roles"]["dispatcher"]["effect"],
            0,
        )

    def test_private_packet_and_grading_failure(self):
        def observer(arm, name, index, data):
            if arm["id"] == "reference":
                return {"execution": "failed"}
            return {"execution": "observed", "observation": {}}

        receipt = self.measure(observer)
        group = receipt["analysis"]["dispatcher"]
        self.assertEqual(group["arms"]["reference"]["graded"], 0)
        self.assertEqual(len(group["vs_baseline"]["challenger"]["changes"]), 16)
        self.assertEqual(view.blind(receipt, "reference", "challenger", None), ([], {}))
        denied = {k: v for k, v in receipt.items() if k not in {"receipt_digest", "blind_export"}}
        with self.assertRaisesRegex(ValueError, "not enrolled"):
            view.blind(view.seal(denied), "reference", "challenger", None)
