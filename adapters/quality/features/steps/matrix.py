from pathlib import Path
from tempfile import TemporaryDirectory
from behave import given, when, then
from browser import browser_journey, passive
from findings import file_demo
from monkey import run_monkey
from pairwise import cover


@given("the legacy duplicate-delivery defect is enabled on the synthetic fixture")
def legacy(context):
    context.demo = True


@when("the event generator replays its recorded seed twice")
def replay(context):
    context.a, context.b = (run_monkey(0, demo=context.demo) for _ in range(2))


@then("the same confirmed minimized finding is returned both times")
def confirmed(context):
    assert context.a == context.b
    assert context.a["status"] == "finding"
    assert context.a["minimized"] == ["start", "stop", "start"]


@then("filing the finding twice creates only one private issue")
def retry(context):
    class FakeRoute:
        repo = "example/private"
        created = []

        def find(self):
            return "fixture/1" if self.created else None

        def verify_receipt(self, url):
            assert url == "fixture/1"
            return self.find()

        def create(self, body):
            self.created.append(body)
            return "fixture/1"

    route = FakeRoute()
    with TemporaryDirectory() as directory:
        db = Path(directory) / "reports.db"
        first, second = (file_demo(route, db, context.a["seed"]) for _ in range(2))
    assert (first["status"], second["status"]) == ("created", "deduplicated")
    assert first["url"] == second["url"] and len(route.created) == 1


@given("a kill switch already exists")
def killed(context):
    context.stop = Path(context.directory.name) / "stop"
    context.stop.touch()


@when("the event generator runs")
def run(context):
    context.result = run_monkey(0, stop=context.stop)


@then("the run is stopped before any event is delivered")
def no_events(context):
    assert context.result["status"] == "stopped" and context.result["delivered"] == 0


@when("the generated cases exercise the synthetic dashboard")
def generated(context):
    context.report = cover(Path(context.directory.name))


@then("every feasible pair was generated and executed successfully")
def coverage(context):
    r = context.report
    assert r["status"] == "passed" and r["feasible"] == r["generated"] == r["executed"] > 0
    assert not r["missing_generated"] and not r["missing_executed"]


@given("the browser suite is {suite} with video {video}")
def enabled(context, suite, video):
    context.suite, context.video = suite == "enabled", video == "default"


@when("I inspect the synthetic job in the browser")
def inspect_job(context):
    context.result = browser_journey(Path(context.directory.name), context.suite, context.video)


@then("the suite reports {result} and the recording is {recording}")
def captured(context, result, recording):
    actual = context.result
    assert (actual["status"], actual["video"]) == (result, recording)
    videos = list(Path(context.directory.name).rglob("*.webm"))
    if recording == "verified":
        assert len(videos) == 1 and actual["frames"] > 0
    else:
        assert videos == []


@when("the passive HTTP policy check inspects the fixture")
def scan(context):
    context.result = passive()


@then("it reports the observed headers for the synthetic response")
def protected(context):
    assert context.result["status"] == "passed"
    assert context.result["headers"]["X-Content-Type-Options"] == "nosniff"


@given("the secret scanner executable is unavailable")
def missing_scanner(context):
    import os
    from shutil import which
    git = which("git")
    assert git
    sandbox = Path(context.directory.name)
    (sandbox / "git").symlink_to(git)
    context.path = os.environ["PATH"]
    os.environ["PATH"] = str(sandbox)
    context.add_cleanup(os.environ.__setitem__, "PATH", context.path)


@when("its gate is run against the adapter")
def scan_missing(context):
    from scanners import checked_scan
    context.scan = checked_scan("secrets")


@then("the result identifies an execution error")
def blocked(context):
    assert context.scan["status"] == "error" and "detect-secrets" in context.scan["reason"]
