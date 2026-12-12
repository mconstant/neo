from concurrent.futures import ThreadPoolExecutor
import json
import subprocess
import sys
import threading
import time


from behave import given, when, then
from control import Blocked, Control, git


@given("a registered project with two local writer slots")
def setup(c):
    repo = c.root / "base"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.email", "fixture@example.invalid")
    git(repo, "config", "user.name", "Fixture")
    (repo / "shared").write_text("baseline")
    git(repo, "add", "shared")
    git(repo, "commit", "-m", "fixture")
    git(repo, "remote", "add", "origin", "https://github.com/example/fixture.git")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    c.repo = repo
    features = {
        k: {"default": True, "requires": []} for k in ["dispatch", "parallel", "plan"]
    }
    features["plan"]["requires"] = ["dispatch"]
    (c.root / "features.json").write_text(
        json.dumps({"version": 1, "features": features})
    )
    for project in ["one", "two"]:
        policy = {
            "version": 1,
            "project": project,
            "branch": "main",
            "repository": git(repo, "remote", "get-url", "origin"),
            "writer_limit": 2,
            "required_gates": ["plan"],
            "limits": {"attempts": 2, "codex_seconds": 60, "max_dependencies": 2},
            "settings": {},
            "features": {},
            "principals": {"tester": ["start", "status", "stop", "plan"]},
            "environment": "local-development",
        }
        (c.root / (project + ".json")).write_text(json.dumps(policy))
    c.ctrl = Control(
        c.root, c.root / "state", {"one": str(repo), "two": str(repo)}, "tester"
    )


@when("two concurrent delivery workers start separate changes and stage their work")
def write(c):
    barrier = threading.Barrier(2, timeout=10)

    def worker(name):
        job = c.ctrl.start("one", name, name, [])
        from pathlib import Path

        path = Path(job["tree"])
        (path / "shared").write_text(name)
        barrier.wait()
        git(path, "add", "shared")
        barrier.wait()
        return (
            job,
            git(path, "show", ":shared"),
            git(path, "rev-parse", "--git-path", "index"),
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        c.results = list(pool.map(worker, ["first", "second"]))


@then("each index contains only its own version and the base stays clean")
def isolated(c):
    assert [r[1] for r in c.results] == ["first", "second"]
    assert c.results[0][2] != c.results[1][2]
    assert (
        git(c.repo, "status", "--porcelain") == ""
        and git(c.repo, "show", ":shared") == "baseline"
    )


@then("redelivery returns the original worktree")
def replay(c):
    assert c.ctrl.start("one", "first", "first", []) == c.results[0][0]


@when("the maintainer stops the project")
def stop(c):
    c.ctrl.switch("one", "*", True)


@then("a new change is blocked before any branch is created")
def denied(c):
    try:
        c.ctrl.start("one", "forbidden", "blocked", [])
    except Blocked as e:
        assert "stopped" in str(e)
    else:
        raise AssertionError("dispatch succeeded")
    assert not git(c.repo, "branch", "--list", "task/forbidden")


@when("a stop arrives during a managed worker step")
def inflight(c):
    c.ctrl.start("one", "work", "plan", [])
    with ThreadPoolExecutor() as pool:
        future = pool.submit(
            c.ctrl.supervise,
            "one",
            "work",
            "plan",
            [sys.executable, "-c", "import time; time.sleep(30)"],
            c.root,
            subprocess.DEVNULL,
            subprocess.DEVNULL,
            15,
        )
        until = time.monotonic() + 5
        while time.monotonic() < until:
            with c.ctrl.db() as db:
                if db.execute("select state from job").fetchone()[0] == "running":
                    break
            time.sleep(0.02)
        else:
            raise AssertionError("worker did not start")
        start = time.monotonic()
        c.ctrl.switch("one", "plan", True)
        try:
            future.result(timeout=3)
        except Blocked as e:
            assert "stopped" in str(e)
        else:
            raise AssertionError("step succeeded")
        c.elapsed = time.monotonic() - start


@then("its process group ends within three seconds and the job records a stop")
def bounded(c):
    assert c.elapsed < 3
    with c.ctrl.db() as db:
        assert db.execute("select state from job").fetchone()[0] == "stopped"


@when("a change depends on an incomplete job")
def depends(c):
    c.ctrl.start("one", "parent", "parent", [])
    try:
        c.ctrl.start("one", "child", "child", ["parent"])
    except Blocked as e:
        assert "unresolved" in str(e)
    else:
        raise AssertionError("dependency ignored")


@then("the dependent branch does not exist")
def absent(c):
    assert not git(c.repo, "branch", "--list", "task/child")


@when("the maintainer disables planning for one project")
def disable(c):
    c.ctrl.switch("one", "plan", True)


@then("the other project can still plan")
def independent(c):
    with c.ctrl.db() as db:
        assert c.ctrl.effective(db, "one")["features"]["plan"] == "stopped"
        assert c.ctrl.effective(db, "two")["features"]["plan"] == "enabled"
