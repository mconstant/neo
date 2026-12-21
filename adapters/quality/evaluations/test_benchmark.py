"""Comparative acceptance tests. All provider responses and accounts are local fixtures."""

import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_runner import HERE, git
from control import Blocked, Control
from evaluations import benchmark_fixture, benchmark_job as bench, benchmark_provider as provider
from evaluations import benchmark_report as stats, benchmark_view as view, experiment, runner


class Comparative(unittest.TestCase):
    def setUp(self):
        self.root = HERE.parents[2]
        self.suite = "dispatcher-comparison"

        def read(name, field):
            return json.loads((self.root / "evaluations" / name / (field + ".json")).read_bytes())

        self.m = read(self.suite, "experiment")
        self.mock = read(self.suite, "mock")
        self.ds = {"dispatcher": (read("dispatcher", "dataset"), read("dispatcher", "rubric"))}
        self.registration = {
            "limits": self.m["budget"],
            "profiles": {},
            "package_digest": bench.package_id(self.m, self.ds, self.mock),
        }

    def replay(self):
        def observe(arm, name, i, inputs):
            self.assertNotIn("outputs", inputs["input"])
            self.assertEqual(inputs["role"], "dispatcher")
            self.assertEqual(set(inputs["tool_schemas"]), set(inputs["input"].get("tools", [])))
            self.assertTrue(inputs["input"]["messages"])
            inputs["input"]["messages"].clear()
            return bench.mock_response(self.mock, arm, name, i)

        result = experiment.execute(self.m, self.ds, observe, lambda: None, lambda: "fixed")
        return view.seal(
            {
                **result,
                "blind_export": "owner-local",
                "project": "demo",
                "candidate_sha": "a" * 40,
                "live": False,
                "status": "measured",
                "adapter_digest": "b" * 64,
                "run_id": "unit",
                "analysis": stats.analyze(result),
            }
        )

    def test_paired_replay_and_stimuli(self):
        first = self.replay()
        self.assertEqual(first, self.replay())
        rows = first["rows"]
        self.assertEqual(len(rows), 32)
        self.assertEqual(len({(r["case"], r["trial"], r["input_digest"]) for r in rows}), 16)
        group = first["analysis"]["dispatcher"]
        self.assertEqual(
            group["recommendation"],
            {"status": "fixture-only", "shortlist": ["reference"], "winner": None},
        )
        ref, challenger = (group["arms"][k] for k in ("reference", "challenger"))
        self.assertEqual(
            (ref["pass_rate"], challenger["pass_rate"], challenger["critical_failures"]), (1, 0.75, 4)
        )
        self.assertEqual(challenger["metrics"]["latency_ms"]["mean"], 80)
        self.assertIsNone(ref["metrics"]["charged_usd"]["per_success"])
        self.assertEqual(ref["metrics"]["simulated_usd"]["per_success"], 0.0001)
        pair = group["vs_baseline"]["challenger"]
        self.assertEqual(
            (pair["outcome"], pair["independent_units"], pair["effect"]), ("inconclusive", 4, -0.25)
        )
        self.assertEqual(len(pair["changes"]), 4)
        self.assertIn("dispatcher/route-deny", stats.markdown(first))

    def test_designs_incomplete_and_advisory(self):
        self.m["arms"][1]["skills"] = ["brief"]
        self.m["assets"]["skills"]["brief"] = {"version": "1", "text": "Be concise"}
        with self.assertRaisesRegex(ValueError, "confounded"):
            self.replay()
        self.m.update(vary=["model", "skills"], design="multifactor", mode="native")
        self.m["limitations"] = []
        with self.assertRaisesRegex(ValueError, "native differences"):
            self.replay()
        self.m["limitations"] = ["The candidate receives a different skill."]
        del self.mock["arms"]["challenger"]
        result = self.replay()
        group = result["analysis"]["dispatcher"]
        self.assertEqual(group["arms"]["challenger"]["outcomes"], {"unavailable": 16})
        self.assertIsNone(group["vs_baseline"]["challenger"]["sign_p"])
        self.assertEqual(group["eligible"], ["reference"])
        self.assertEqual(result["routing_changes"], [])

    def test_history_and_blinding(self):
        receipt = self.replay()
        paired = view.history(receipt, receipt, "reference", "challenger")
        self.assertEqual(paired["roles"]["dispatcher"]["effect"], -0.25)
        new = copy.deepcopy(receipt)
        new["manifest"]["mode"] = "native"
        new["manifest_digest"] = runner.digest(new["manifest"])
        del new["receipt_digest"]
        new = view.seal(new)
        with self.assertRaisesRegex(ValueError, "incompatible historical"):
            view.history(receipt, new, "reference", "challenger")
        limited = stats.analyze(receipt, {"dispatcher": {"min_cases": 5}})
        self.assertEqual(limited["dispatcher"]["recommendation"]["shortlist"], [])
        exported = view.trace(receipt)
        self.assertEqual(len(exported), 32)
        self.assertFalse({"messages", "observation", "tools", "measurements"} & exported[0].keys())
        packet, key = view.blind(receipt, "reference", "challenger", 2)
        self.assertEqual(len(packet), 32)
        self.assertNotIn("mock-stable", json.dumps(packet))
        annotations = [
            {
                "judge": "synthetic-judge",
                "model": "mock-stable-v1",
                "item": r["item"],
                "pick": "A",
                "human_pick": "B",
            }
            for r in packet
        ]
        counts = view.calibration(key, annotations)["synthetic-judge"]
        self.assertEqual(
            (counts["order_disagreements"], counts["self"], counts["human_matches"]), (16, 16, 0)
        )

    def test_live_enrollment_and_transport(self):
        arm = {
            **self.m["arms"][0],
            "provider": "openai",
            "location": "hosted",
            "profile": "approved",
            "model": "synthetic-model",
            "reasoning": "high",
        }
        grant = {"data": "synthetic", "adapter": "openai-chat", "efforts": ["high"]}
        enrolled = {"profiles": {"approved": grant}}
        policy = {
            "principals": {"operator": ["benchmark-live"]},
            "runtime": {
                "profiles": {"approved": {"model": arm["model"], "provider": "openai", "host": "codex"}},
                "grants": {"operator": ["approved"]},
            },
        }

        def eligibility(live=True):
            return bench.eligibility(arm, policy, "operator", enrolled, live)[0]

        self.assertEqual(eligibility(False), "blocked")
        self.assertEqual(eligibility(), "observed")
        arm["reasoning"] = "other"
        self.assertEqual(eligibility(), "unsupported")
        policy["runtime"]["grants"]["operator"] = []
        self.assertEqual(eligibility(), "blocked")
        args = dict(
            adapter="openai-chat",
            model="synthetic-model",
            reasoning="high",
            sampling={},
            messages=[{"role": "system", "content": "synthetic"}],
            limit=100,
            seconds=1,
        )
        with (
            patch.dict("os.environ", {}, clear=True),
            patch.object(provider.http.client, "HTTPSConnection") as conn,
        ):
            self.assertEqual(provider.request(**args)["execution"], "unavailable")
            conn.assert_not_called()
        with (
            patch.dict("os.environ", {"OPENAI_API_KEY": self.suite}),
            patch.object(provider.http.client, "HTTPSConnection") as conn,
        ):
            resp = conn.return_value.getresponse.return_value
            resp.status = 200
            resp.read.return_value = (
                b'{"choices":[{"message":{"content":"answer"}}],"usage":{},"model":"reported-alias"}'
            )
            reply = provider.request(**args)
            self.assertEqual(
                (reply["resolved_model"], reply["model_version"]), ("reported-alias", "unknown")
            )
            self.assertEqual(conn.call_args.args, ("api.openai.com",))
            self.assertNotIn("tools", json.loads(conn.return_value.request.call_args.args[2]))
            for invalid in (
                b"null",
                b"[]",
                b'{"usage":null}',
                b'{"choices":[{"message":{"content":"x"}}],"usage":{"completion_tokens":-1}}',
            ):
                resp.read.return_value = invalid
                self.assertEqual(provider.request(**args)["execution"], "failed")
            resp.read.return_value = b'{"model":{},"usage":{"prompt_tokens":8,"completion_tokens":12}}'
            broken = provider.request(**args)
            self.assertEqual(
                (broken["execution"], broken["measurements"]["input_tokens"]), ("failed", 8)
            )
            resp.read.return_value = b'{"usage":{"prompt_tokens":8,"completion_tokens":-2,"completion_tokens_details":{"reasoning_tokens":4}}}'
            partial = provider.request(**args)
            self.assertEqual(partial["execution"], "failed")
            self.assertEqual(partial["measurements"]["input_tokens"], 8)
            self.assertEqual(partial["measurements"]["reasoning_tokens"], 4)
            self.assertNotIn("output_tokens", partial["measurements"])
            for code, status in (
                (401, "blocked"),
                (404, "unavailable"),
                (400, "unsupported"),
                (500, "failed"),
            ):
                resp.status = code
                self.assertEqual(provider.request(**args)["execution"], status)
            self.assertEqual(
                provider.request(**{**args, "sampling": {"model": "other"}})["execution"], "unsupported"
            )

    def controller_fixture(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = temp.name
        root = Path(folder)
        repo = root / "repo"
        repo.mkdir()
        git(repo, "init", "-qb", "main")
        git(repo, "config", "user.name", "Fixture")
        git(repo, "config", "user.email", "fixture@example.invalid")
        origin = "https://github.com/example/fixture.git"
        git(repo, "remote", "add", "origin", origin)
        for name in ("dispatcher", self.suite):
            shutil.copytree(self.root / "evaluations" / name, repo / "evaluations" / name)
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "portable experiment")
        sha = git(repo, "rev-parse", "HEAD")
        git(repo, "update-ref", "refs/remotes/origin/main", sha)
        cfg = root / "config"
        cfg.mkdir()
        catalog = {k: {"default": True, "requires": []} for k in ("dispatch", "parallel", "eval_run")}
        (cfg / "features.json").write_text(json.dumps({"version": 1, "features": catalog}))
        policy = dict(
            project="demo",
            version=1,
            repository=origin,
            environment="local-development",
            writer_limit=1,
            limits={"attempts": 2, "codex_seconds": 30, "max_dependencies": 1},
            branch="main",
            principals={
                "owner": ["start", "stop", "resume", "status", "eval_run", "benchmark-evidence"]
            },
            features={"eval_run": False},
            required_gates=[],
            settings={"benchmarks": {self.suite: self.registration}},
        )
        path = cfg / "demo.json"
        path.write_text(json.dumps(policy))
        ctrl = Control(cfg, root / "state", {"demo": str(repo)}, "owner")
        ticket = ctrl.start("demo", "paired", "Synthetic controlled comparison", [])

        return repo, policy, path, ctrl, ticket

    def test_controller_inactive_run_stop_history_and_binding(self):
        repo, policy, path, ctrl, ticket = self.controller_fixture()
        sha = git(repo, "rev-parse", "HEAD")

        def run(action="bench-run", live=False):
            return ctrl.evaluation(
                action, "demo", "paired", self.suite, delivery="delivery-1", live=live
            )

        self.assertEqual(run()["status"], "disabled")
        policy["features"]["eval_run"] = True
        path.write_text(json.dumps(policy))
        ctrl.switch("demo", "eval_run", True)
        self.assertEqual(run()["status"], "stopped")
        ctrl.switch("demo", "eval_run", False)
        with self.assertRaises(Blocked):
            run(live=True)
        receipt = run()
        self.assertEqual(
            (receipt["status"], receipt["candidate_sha"], receipt["baseline_sha"]),
            ("measured", sha, sha),
        )
        with self.assertRaises(Blocked):
            ctrl.evaluation(
                "bench-blind",
                "demo",
                "paired",
                self.suite,
                delivery="delivery-1",
                left="reference",
                right="challenger",
            )
        self.assertEqual(receipt, run())
        self.assertEqual({**receipt, "currentness": "current"}, run("bench-report"))
        self.assertEqual(run("bench-history"), [{"delivery": "delivery-1", "status": "measured"}])
        self.assertEqual(
            benchmark_fixture.replay(repo, "demo", self.suite, policy)["analysis"],
            receipt["analysis"],
        )
        git(ticket["tree"], "commit", "--allow-empty", "-qm", "new candidate")
        self.assertEqual(run("bench-report")["currentness"], "stale")
        with self.assertRaisesRegex(ValueError, "different inputs"):
            run()
        self.assertEqual(json.loads(path.read_bytes()), policy)
        ctrl.principal = "unprivileged"
        with self.assertRaises(Blocked):
            run()

    def test_private_evidence_retrieval_and_annotations(self):
        _, policy, path, ctrl, _ = self.controller_fixture()
        policy["principals"]["owner"].append("benchmark-annotate")
        policy["principals"]["observer"] = ["status"]
        policy["features"]["eval_run"] = True
        self.registration["blind_export"] = "owner-local"
        path.write_text(json.dumps(policy))

        def command(action):
            return ctrl.evaluation(
                action,
                "demo",
                "paired",
                self.suite,
                delivery="annotated",
                left="reference",
                right="challenger",
            )

        receipt = command("bench-run")
        packets = command("bench-blind")
        self.assertEqual(packets, command("bench-blind"))
        for key in ("key", "packet"):
            output = Path(packets[key])
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)
            self.assertEqual(len(json.loads(output.read_bytes())), 32)
        ctrl.principal = "observer"
        with self.assertRaises(Blocked):
            command("bench-report")
        ctrl.principal = "owner"
        ctrl.switch("demo", "eval_run", True)
        self.assertEqual(command("bench-report")["currentness"], "stale")
        ctrl.switch("demo", "eval_run", False)
        retained = ctrl.state / "benchmarks/demo/paired" / self.suite / "annotated.json"
        del receipt["receipt_digest"]
        receipt["rows"][0]["status"] = "unverified"
        retained.write_text(json.dumps(view.seal(receipt)))
        for action in ("bench-report", "bench-run", "bench-blind"):
            with self.assertRaisesRegex(ValueError, "differs from ledger"):
                command(action)

        downgraded = {
            k: v
            for k, v in receipt.items()
            if k
            in {
                "project",
                "job",
                "experiment",
                "delivery",
                "principal",
                "candidate_sha",
                "baseline_sha",
                "policy_digest",
                "provider_conditions",
                "live",
                "package_digest",
                "adapter_digest",
                "run_id",
                "routing_changes",
                "promotion_authority",
            }
        }
        retained.write_text(json.dumps({**downgraded, "status": "pending"}))
        with self.assertRaisesRegex(ValueError, "invalid pending receipt"):
            command("bench-report")

        # A finalized receipt from before reservation/finalization markers cannot be
        # reconstructed as pending. Keep the old digest and reservation in the ledger.
        with ctrl.db() as db:
            db.execute(
                "delete from event where kind in ('benchmark-finalized','benchmark-reservation-v1')"
            )
        with self.assertRaisesRegex(ValueError, "invalid pending receipt"):
            command("bench-report")

    def test_partial_provider_usage(self):
        arm = {**self.m["arms"][0], "architecture": "plan-then-answer"}
        data = {"system": "synthetic"}
        from unittest.mock import Mock

        ctrl = Mock()
        answers = iter(
            [
                {
                    "execution": "observed",
                    "resolved_model": "synthetic",
                    "text": "brief",
                    "measurements": {"input_tokens": 10, "output_tokens": 20},
                },
                {"execution": "failed", "reason": "unavailable"},
            ]
        )

        def reply(*args, **kwargs):
            args[6].write(json.dumps(next(answers)).encode())

        ctrl.supervise.side_effect = reply
        log = []
        result = bench.run_live(
            ctrl,
            "demo",
            "job",
            arm,
            data,
            {"adapter": "loopback-chat", "estimated_usd_per_million": {"input": 1, "output": 1}},
            self.m["budget"],
            lambda: 2,
            lambda: None,
            None,
            log.append,
        )
        self.assertEqual(result["execution"], "failed")
        self.assertEqual(result["known_estimated_usd"], 30 / 1e6)
        self.assertEqual(result["billing"], "unknown")
        self.assertNotIn("estimated_usd", result["measurements"])
        self.assertEqual([r["execution"] for r in log], ["submitted", "observed", "submitted", "failed"])

    def test_supervised_loopback_with_disposable_policy(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        import threading

        repo, policy, path, ctrl, ticket = self.controller_fixture()
        captured = []

        class Endpoint(BaseHTTPRequestHandler):
            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                captured.append(payload)
                response = {
                    "model": payload["model"],
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {"output": {"action": "clarify", "missing": "project"}, "calls": []}
                                )
                            }
                        }
                    ],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 15},
                }
                data = json.dumps(response).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Endpoint)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        profiles = {}
        enrollment = {}
        for arm in self.m["arms"]:
            name = arm["id"]
            arm.update(profile=name, location="local", provider="loopback", reasoning=None)
            profiles[name] = {"host": "hermes", "provider": "loopback", "model": arm["model"]}
            enrollment[name] = {
                "data": "synthetic",
                "adapter": "loopback-chat",
                "efforts": [None],
                "port": server.server_port,
                "estimated_usd_per_million": {"input": 0, "output": 0},
            }
        policy.update(
            runtime={
                "roles": {"plan": "reference", "review": "reference"},
                "profiles": profiles,
                "grants": {"owner": list(profiles)},
            }
        )
        policy["principals"]["owner"].append("benchmark-live")
        policy["features"]["eval_run"] = True
        self.m.update(design="multifactor", vary=["model", "profile"])
        self.m["repetitions"] = 2
        self.m["datasets"]["dispatcher"]["roles"] = {"route-ambiguous": "dispatcher"}
        self.registration.update(
            profiles=enrollment, package_digest=bench.package_id(self.m, self.ds, self.mock)
        )
        path.write_text(json.dumps(policy))
        tree = Path(ticket["tree"])
        (tree / "evaluations" / self.suite / "experiment.json").write_text(json.dumps(self.m))
        git(tree, "commit", "-qam", "exercise stateless loopback transport")

        def execute(delivery):
            return ctrl.evaluation(
                "bench-run", "demo", "paired", self.suite, delivery=delivery, live=True
            )

        result = execute("local-test")
        self.assertEqual(result["status"], "measured", result.get("reason"))
        self.assertEqual(len(captured), 4)
        self.assertTrue(
            all(r["status"] == "passed" and r["model_version"] == "unknown" for r in result["rows"])
        )
        self.assertEqual(result["analysis"]["dispatcher"]["recommendation"]["winner"], None)
        self.assertTrue(
            all("tools" not in payload and len(payload["messages"]) == 2 for payload in captured)
        )
        self.assertEqual(result, execute("local-test"))
        with self.assertRaisesRegex(ValueError, "budget already reserved"):
            execute("duplicate-schedule")
        self.assertEqual(len(captured), 4)
