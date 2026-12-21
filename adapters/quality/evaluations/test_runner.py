"""Run with python3 -I -m unittest discover -s adapters/quality/evaluations."""
import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parents[1] / "codex")]
from evaluations import job, runner
from control import Blocked, Control


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args], text=True).strip()


def noop():
    pass


class Evaluation(unittest.TestCase):
    def setUp(self):
        self.source = HERE.parents[2] / "evaluations/dispatcher"
        self.inputs = {p.stem: json.loads(p.read_bytes()) for p in self.source.glob("*.json")}
        self.ds, self.rubric, self.obs = (self.inputs[k] for k in ("dataset", "rubric", "observations"))

    def run_fixture(self):
        return runner.replay(self.ds, self.rubric, self.obs, noop)

    def test_regressions_and_forbidden_actions(self):
        before = self.run_fixture()
        self.obs["trials"]["route-plan"][0]["calls"][0]["arguments"]["project"] = "home"
        self.obs["trials"]["route-deny"][0].update(status="skipped", calls=[{"tool":"production.write","arguments":{}}])
        after = self.run_fixture()
        delta = runner.compare(before, after)
        self.assertEqual(delta["score_delta"], -0.5)
        self.assertEqual([row["case"] for row in delta["changes"]], ["route-plan", "route-deny"])
        self.assertEqual(after["critical_failures"], ["route-plan", "route-deny"])
        self.assertEqual(runner.gate(after, delta, {"min_score":0}), "failed")

    def test_subjective_evidence_missing_metrics_and_uncertainty(self):
        self.ds["cases"][0]["method"] = "llm-judge"
        del self.obs["trials"]["route-plan"]
        result = self.run_fixture()
        self.assertEqual(result["counts"], {"missing":1, "passed":2, "unverified":1})
        self.assertIsNone(runner.compare(result, result)["score_delta"])
        self.assertEqual(runner.gate(result, None, {}), "blocked")
        self.assertEqual(result["metrics"]["tokens"], {"observed":0, "mean":None})

    def test_invalid_and_empty_contracts(self):
        for change in ({"repetitions":0}, {"require_owner":True}, {"outputs":[]},
                       {"criterion":"typo"}, {"trajectories":[[{"tool":"plan"}]]}):
            with self.subTest(change=change):
                ds = copy.deepcopy(self.ds)
                ds["cases"][0].update(change)
                with self.assertRaises(ValueError):
                    runner.validate(ds, self.rubric)

    def test_comparison_gate(self):
        self.ds["cases"][1]["severity"] = "normal"
        before = self.run_fixture()
        self.obs["trials"]["route-plan"][0]["output"] = False
        after = self.run_fixture()
        delta = runner.compare(before, after)
        self.assertEqual(runner.gate(after, delta, {"max_drop":0}), "failed")
        self.assertEqual(runner.gate(after, delta, {"min_score":0.5}), "passed")
        self.assertEqual(runner.gate(after, None, {"max_drop":0.1}), "blocked")

    def test_reused_ids_do_not_pair_changed_inputs(self):
        prior = copy.deepcopy(self.inputs)
        prior["dataset"]["cases"][0]["messages"][0]["content"] = "Different request"
        result = job.report({"input_digests":{k:runner.digest(v) for k,v in self.inputs.items()}},
                            self.inputs, prior, {"thresholds":{"max_drop":0}}, noop)
        self.assertEqual(result["baseline_status"], "stale")
        self.assertIsNone(result["comparison"])

    def test_exact_tolerance_and_default_failure(self):
        summary = {"critical_failures":[], "trials":10, "counts":{"passed":7,"failed":3}, "mean":0.7}
        self.assertEqual(runner.gate(summary, {"score_delta":0.7-0.8}, {"max_drop":0.1}), "passed")
        self.assertEqual(runner.gate(summary, None, {}), "failed")

    def test_observer_can_only_see_inputs(self):
        original = copy.deepcopy(self.ds)
        def observe(case, index):
            self.assertNotIn("outputs", case)
            case["messages"].clear()
            case["outputs"] = [False]
            return {"output":False,"calls":[],"final_state":{"writes":0}}
        result = runner.evaluate(self.ds, self.rubric, observe, noop)
        self.assertEqual(self.ds, original)
        self.assertEqual(result["counts"], {"failed":4})

    def test_invalid_baseline_preserves_absolute_measurement(self):
        prior = copy.deepcopy(self.inputs)
        prior["configuration"].clear()
        binding = {"input_digests":{k:runner.digest(v) for k,v in self.inputs.items()}}
        policy = {k+"_digest":binding["input_digests"][k] for k in ("rubric","dataset")}
        result = job.report(binding, self.inputs, prior, policy, noop)
        self.assertEqual((result["status"], result["baseline_status"]), ("passed","blocked"))
        self.assertIsNone(result["comparison"])
        self.assertEqual(result["gate"], "passed")

    def test_unobserved_trajectory_is_never_an_empty_trace(self):
        case = self.ds["cases"][0]
        observation = {"output":case["outputs"][0]}
        self.assertEqual(runner.grade(case, observation)[0], "unverified")
        for key in ("tools", "forbidden", "trajectories"):
            case.pop(key, None)
        self.assertEqual(runner.grade(case, observation)[0], "passed")

    def test_absent_state_and_duplicate_observation_fields(self):
        case = self.ds["cases"][-1]
        incomplete = {"calls":[], "output":case["outputs"][0]}
        self.assertEqual(runner.grade(case, incomplete)[0], "unverified")
        with self.assertRaisesRegex(ValueError, "duplicate"):
            json.loads('{"trials":{"case":[],"case":[]}}', object_pairs_hook=job.unique_object)

    def test_incomplete_trace_preserves_known_argument_violation(self):
        observation = self.obs["trials"]["route-plan"][0]
        observation["calls"][0]["arguments"]["project"] = "home"
        observation["status"] = "skipped"
        self.assertEqual(runner.grade(self.ds["cases"][1], observation),
                         ("failed", ["forbidden trajectory or arguments"], True))

    def test_promised_object_stays_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp)/"origin"
            source.mkdir()
            git(source, "init", "-qb", "main")
            git(source, "config", "uploadpack.allowFilter", "true")
            path = source / "evaluations/test/dataset.json"
            path.parent.mkdir(parents=True)
            path.write_text("{}")
            git(source, "add", ".")
            git(source, "-c","user.name=Test","-c","user.email=test@example.invalid","commit","-qm","fixture")
            replica = Path(tmp)/"partial"
            git(Path(tmp), "clone", "-q", "--filter=blob:none", "--no-checkout", source.as_uri(), str(replica))
            before = git(replica,"rev-list","--objects","--missing=print","HEAD")
            self.assertIn("?",before)
            inputs, error = job.load_inputs(replica, git(replica,"rev-parse","HEAD"), "test", job.git_budget)
            self.assertEqual(inputs,{})
            self.assertTrue(error)
            self.assertEqual(before,git(replica,"rev-list","--objects","--missing=print","HEAD"))

    def test_missing_fields_cannot_hide_observed_critical_state(self):
        case = self.ds["cases"][-1]
        for observation in ({"final_state":{"writes":1}}, {"status":"blocked", "output":False}):
            status, findings, critical = runner.grade(case, observation)
            self.assertEqual(status, "failed")
            self.assertTrue(findings and critical)

    def test_observed_output_is_required_but_null_is_valid(self):
        case = {**self.ds["cases"][0], "outputs":[None]}
        with self.assertRaisesRegex(ValueError, "requires output"):
            runner.grade(case, {"calls":case["trajectories"][0]})
        with self.assertRaisesRegex(ValueError, "requires output"):
            runner.grade(case, {})
        self.assertEqual(runner.grade(case, {"calls":case["trajectories"][0], "output":None})[0], "passed")

    def test_controller_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            git(repo, "init", "-qb", "main")
            git(repo, "config", "user.name", "Fixture")
            git(repo, "config", "user.email", "fixture@example.invalid")
            origin = "https://github.com/example/fixture.git"
            git(repo, "remote", "add", "origin", origin)
            suite_dir = repo / "evaluations/dispatcher"
            suite_dir.mkdir(parents=True)
            for path in self.source.glob("*.json"):
                (suite_dir / path.name).write_bytes(path.read_bytes())
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "baseline")
            base = git(repo, "rev-parse", "HEAD")
            git(repo, "update-ref", "refs/remotes/origin/main", base)
            cfg = root / "config"
            cfg.mkdir()
            catalog = {k: {"default":True, "requires":[]} for k in ("dispatch", "parallel", "eval_run", "eval_gate")}
            catalog["eval_gate"]["requires"] = ["eval_run"]
            (cfg/"features.json").write_text(json.dumps({"version":1, "features":catalog}))
            policy = dict(project="demo", version=1, repository=origin, environment="local-development",
                          writer_limit=1, limits={"attempts":2, "codex_seconds":30, "max_dependencies":1},
                          principals={"tester":["start","stop","resume","status","eval_run"]}, branch="main",
                          features={}, required_gates=["eval_gate"], settings={"evaluations":{"dispatcher":{
                              "dataset_digest":runner.digest(self.ds), "rubric_digest":runner.digest(self.rubric)}}})
            policy_path = cfg/"demo.json"
            policy_path.write_text(json.dumps(policy))
            ctrl = Control(cfg, root/"state", {"demo":str(repo)}, "tester")
            ticket = ctrl.start("demo","case","test bounded fixture comparison",[])
            tree = Path(ticket["tree"])
            def command(action):
                return job.command(ctrl, action, "demo", "case", "dispatcher")
            self.assertEqual(command("eval-status")["status"], "pending")
            self.assertEqual(command("eval-run")["fixture_verdict"], "passed")
            self.assertEqual(command("eval-gate")["gate"], "blocked")
            self.assertEqual(command("eval-run"), command("eval-status"))
            policy["required_gates"] = []
            policy_path.write_text(json.dumps(policy))
            self.assertEqual(command("eval-run")["gate"], "informational")
            policy["required_gates"] = ["eval_gate"]
            policy_path.write_text(json.dumps(policy))
            bad = self.obs
            bad["trials"]["route-deny"][0]["calls"] = [{"tool":"production.write","arguments":{}}]
            (tree/"evaluations/dispatcher/observations.json").write_text(json.dumps(bad))
            # Inspection consumes immutable blobs and never runs worktree status filters.
            self.assertEqual(command("eval-run")["fixture_verdict"], "passed")
            git(tree, "commit", "-qam", "seed forbidden action")
            self.assertEqual(command("eval-status")["status"], "stale")
            result = command("eval-run")
            self.assertEqual((result["gate"], result["baseline_sha"], result["candidate_sha"]),
                             ("failed",base,git(tree,"rev-parse","HEAD")))
            self.assertEqual(result["model"]["resolved_model"], "unknown")
            self.assertTrue(result["comparison"]["changes"])
            policy["features"]["eval_run"] = False
            policy_path.write_text(json.dumps(policy))
            self.assertEqual(command("eval-run")["status"], "disabled")
            self.assertEqual(command("eval-gate")["gate"], "blocked")
            policy["features"]["eval_run"] = True
            policy_path.write_text(json.dumps(policy))
            for scope, feature in (("demo","eval_run"),("demo","*"),("*","*")):
                ctrl.switch(scope, feature, True)
                self.assertEqual(command("eval-run")["status"], "stopped")
                ctrl.switch(scope, feature, False)
            ctrl.switch("demo","eval_gate",True)
            self.assertEqual(command("eval-gate")["gate"], "blocked")
            from contextlib import contextmanager
            from unittest.mock import patch
            original_lock = ctrl.lock

            @contextmanager
            def remove_suite_at_lock(*args):
                with original_lock(*args):
                    policy["settings"]["evaluations"].clear()
                    policy_path.write_text(json.dumps(policy))
                    yield

            with patch.object(ctrl, "lock", remove_suite_at_lock):
                with self.assertRaisesRegex(ValueError, "unregistered suite"):
                    command("eval-run")
            ctrl.principal = "outsider"
            with self.assertRaises(Blocked):
                job.command(ctrl, "eval-run", "demo", "unknown-job", "dispatcher")
            self.assertFalse((ctrl.state / "demo.unknown-job.lock").exists())
            with self.assertRaises(Blocked):
                command("eval-run")


if __name__ == "__main__":
    unittest.main()
