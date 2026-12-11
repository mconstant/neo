"""Trusted single-host controller. Generated extensions never execute in this process."""

import argparse
from contextlib import closing, contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time

SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,62}\Z")
HERE = Path(__file__).resolve().parent


class Blocked(ValueError):
    pass


def slug(value):
    if not SLUG.fullmatch(value):
        raise Blocked("expected a lowercase project or request ID")
    return value


def git(repo, *args):
    return subprocess.check_output(
        ["git", "-c", "core.hooksPath=/dev/null", "-C", repo, *args],
        text=True,
        timeout=15,
    ).strip()


def read(path):
    return json.loads(path.read_text())


def load_policy(config, project):
    catalog = read(config / "features.json")
    policy = read(config / (slug(project) + ".json"))
    if (
        catalog["version"] != 1
        or policy["version"] != 1
        or policy["project"] != project
    ):
        raise Blocked("unsupported configuration")
    features = catalog["features"]
    if (
        policy["features"].keys() - features.keys()
        or set(policy["required_gates"]) - features.keys()
    ):
        raise Blocked("unknown feature or gate")
    flags = {k: policy["features"].get(k, v["default"]) for k, v in features.items()}
    for key, spec in features.items():
        if type(flags[key]) != bool or set(spec["requires"]) - features.keys():
            raise Blocked("invalid feature " + key)
    if (
        not 1 <= policy["writer_limit"] <= 8
        or not 1 <= policy["limits"]["codex_seconds"] <= 300
    ):
        raise Blocked("resource limit outside supported range")
    if not re.fullmatch(
        r"https://github[.]com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+[.]git",
        policy["repository"],
    ):
        raise Blocked("unsupported registry origin")
    if (
        type(policy["limits"]["attempts"]) is not int
        or not 1 <= policy["limits"]["attempts"] <= 3
    ):
        raise Blocked("invalid attempt limit")
    if (
        type(policy["limits"]["max_dependencies"]) is not int
        or not 0 <= policy["limits"]["max_dependencies"] <= 16
    ):
        raise Blocked("invalid dependency limit")
    if policy["environment"] != "local-development":
        raise Blocked("unsupported environment")
    return policy, features, flags


class Control:
    def __init__(self, config, state, repos, principal):
        self.config, self.state, self.repos, self.principal = (
            config,
            state,
            repos,
            principal,
        )
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        if state.stat().st_uid != os.getuid() or state.stat().st_mode & 0o077:
            raise Blocked("controller state must be owner-only")
        with self.db() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS job(
              project, id, task, origin, base, branch, tree, deps, principal, env, state,
              attempts INTEGER DEFAULT 0, evidence TEXT DEFAULT '', PRIMARY KEY(project,id));
            CREATE TABLE IF NOT EXISTS stop(project,feature,PRIMARY KEY(project,feature));
            CREATE TABLE IF NOT EXISTS event(project,id,kind,detail,at DEFAULT CURRENT_TIMESTAMP);
            """)

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.state / "jobs.db", timeout=20)) as db:
            db.row_factory = sqlite3.Row
            with db:
                yield db

    def policy(self, project, action):
        policy, features, flags = load_policy(self.config, project)
        if action not in policy["principals"].get(self.principal, []):
            raise Blocked(
                f"{self.principal} lacks {action} on {project} in {policy['environment']}"
            )
        return policy, features, flags

    def effective(self, db, project, action="status"):
        policy, catalog, flags = self.policy(project, action)
        stopped = {
            row[0]
            for row in db.execute(
                "select feature from stop where project in (?, '*')", (project,)
            )
        }
        states = {}

        def resolve(key, path):
            if key in path:
                raise Blocked("cyclic feature dependencies")
            if "*" in stopped or key in stopped:
                return "stopped"
            if not flags[key]:
                return "disabled"
            if any(
                resolve(dep, path | {key}) != "enabled"
                for dep in catalog[key]["requires"]
            ):
                return (
                    "not_applicable"
                    if key == "video" and not flags["browser"]
                    else "blocked"
                )
            return "enabled"

        for key in flags:
            states[key] = resolve(key, set())
        return {
            "project": project,
            "environment": policy["environment"],
            "features": states,
            "settings": policy["settings"],
            "required_gates": policy["required_gates"],
        }

    def switch(self, project, feature, stop):
        with self.db() as db:
            db.execute("begin immediate")
            return self.switch_in(db, project, feature, stop)

    def switch_in(self, db, project, feature, stop):
        action = "stop" if stop else "resume"
        projects = (
            [
                path.stem
                for path in self.config.glob("*.json")
                if path.stem != "features"
            ]
            if project == "*"
            else [project]
        )
        if not projects:
            raise Blocked("empty project registry")
        for item in projects:
            _, catalog, _ = self.policy(item, action)
            if feature != "*" and feature not in catalog:
                raise Blocked("unknown feature")
        if stop:
            db.execute("insert or ignore into stop values(?,?)", (project, feature))
        else:
            db.execute(
                "delete from stop where project=? and feature=?", (project, feature)
            )
        db.execute(
            "insert into event(project,id,kind,detail) values(?,?,?,?)",
            (project, feature, action, self.principal),
        )
        return {"project": project, "feature": feature, "stop": stop}

    def start(self, project, request, task, deps):
        slug(request)
        policy, _, _ = self.policy(project, "start")
        if (
            not task.strip()
            or len(task) > 2048
            or len(deps) > policy["limits"]["max_dependencies"]
        ):
            raise Blocked("invalid task or dependencies")
        repo = Path(self.repos[project]).resolve()
        if git(repo, "remote", "get-url", "origin") != policy["repository"]:
            raise Blocked("checkout origin differs from registry")
        tree = self.state / "worktrees" / project / request
        branch = f"task/{request}"
        with self.db() as db:
            db.execute("begin immediate")
            existing = db.execute(
                "select * from job where project=? and id=?", (project, request)
            ).fetchone()
            if existing and (
                existing["task"],
                existing["deps"],
                existing["principal"],
            ) != (task, json.dumps(deps), self.principal):
                raise Blocked("request ID reused for different intent")
            flags = self.effective(db, project, "start")["features"]
            if flags["dispatch"] != "enabled":
                raise Blocked("dispatch " + flags["dispatch"])
            if existing and existing["state"] != "allocating":
                return dict(existing)
            if not existing:
                for dep in deps:
                    row = db.execute(
                        "select state from job where project=? and id=?",
                        (project, slug(dep)),
                    ).fetchone()
                    if not row or row[0] != "completed":
                        raise Blocked("unresolved dependency " + dep)
                active = db.execute(
                    "select count(*) from job where project=? and state != 'completed'",
                    (project,),
                ).fetchone()[0]
                limit = policy["writer_limit"] if flags["parallel"] == "enabled" else 1
                if active >= limit:
                    raise Blocked("writer slots occupied")
                base = git(
                    repo,
                    "rev-parse",
                    "--verify",
                    "refs/remotes/origin/" + policy["branch"] + "^{commit}",
                )
                if (
                    tree.exists()
                    or subprocess.run(
                        [
                            "git",
                            "-C",
                            repo,
                            "show-ref",
                            "--verify",
                            "--quiet",
                            "refs/heads/" + branch,
                        ]
                    ).returncode
                    == 0
                ):
                    raise Blocked("task path or branch already occupied")
                db.execute(
                    "insert into job values(?,?,?,?,?,?,?,?,?,?,?,0,'')",
                    (
                        project,
                        request,
                        task,
                        policy["repository"],
                        base,
                        branch,
                        str(tree),
                        json.dumps(deps),
                        self.principal,
                        policy["environment"],
                        "allocating",
                    ),
                )
            else:
                base = existing["base"]
        # A durable reservation precedes Git. A retry can adopt a completed allocation.
        with self.lock(project, request), self.db() as db:
            db.execute("begin immediate")
            if (
                self.effective(db, project, "start")["features"]["dispatch"]
                != "enabled"
            ):
                raise Blocked("dispatch stopped")
            if not tree.exists():
                tree.parent.mkdir(parents=True, exist_ok=True)
                git(repo, "worktree", "add", "-b", branch, str(tree), base)
            if (
                git(tree, "rev-parse", "--path-format=absolute", "--git-common-dir")
                != git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
                or git(tree, "branch", "--show-current") != branch
                or git(tree, "rev-parse", "HEAD") != base
            ):
                raise Blocked("worktree identity mismatch during allocation")
            db.execute(
                "update job set state='accepted' where project=? and id=? and state='allocating'",
                (project, request),
            )
            return dict(
                db.execute(
                    "select * from job where project=? and id=?", (project, request)
                ).fetchone()
            )

    @contextmanager
    def lock(self, project, request):
        with (self.state / (slug(project) + "." + slug(request) + ".lock")).open(
            "a"
        ) as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise Blocked("job busy; retry the same request ID") from exc
            yield

    def checkpoint(self, project, request, evidence):
        self.policy(project, "checkpoint")
        if not evidence.strip() or len(evidence) > 4096:
            raise Blocked("missing or oversized evidence locator")
        with self.lock(project, request), self.db() as db:
            row = db.execute(
                "select * from job where project=? and id=?", (project, request)
            ).fetchone()
            if not row or row["state"] == "allocating":
                raise Blocked("job unavailable")
            if row["state"] == "completed" and evidence != row["evidence"]:
                raise Blocked("completed evidence is immutable")
            db.execute(
                "update job set state='completed',evidence=? where project=? and id=?",
                (evidence, project, request),
            )
        return {"job": request, "state": "completed", "evidence": evidence}

    def quality(self, project, request, feature):
        commands = {
            "browser": "browser",
            "pairwise": "pairwise",
            "dast": "passive",
            "monkey": "monkey",
        }
        if feature not in commands:
            raise Blocked("unsupported quality check")
        policy, _, _ = self.policy(project, feature)
        with self.lock(project, request), self.db() as db:
            row = db.execute(
                "select * from job where project=? and id=?", (project, request)
            ).fetchone()
            if not row or row["state"] in ("allocating", "completed"):
                raise Blocked("job unavailable")
            config = self.effective(db, project, feature)
            states = config["features"]
            if states[feature] != "enabled":
                raise Blocked(feature + " " + states[feature])
            store = self.state / "artifacts" / project / request
            args = [
                sys.executable,
                str(HERE.parent / "quality" / "quality.py"),
                "--store",
                str(store),
                commands[feature],
            ]
            if feature == "browser":
                args.append("--enable")
                if states["video"] != "enabled":
                    args.append("--no-video")
            if feature == "monkey":
                settings = policy["settings"]["monkey"]
                args.extend(
                    [
                        "--seed",
                        str(settings["seed"]),
                        "--seconds",
                        str(settings["duration_seconds"]),
                    ]
                )
            with tempfile.TemporaryFile() as out:
                self.supervise(
                    project,
                    request,
                    feature,
                    args,
                    self.state,
                    subprocess.DEVNULL,
                    out,
                    90,
                    watch_video=feature == "browser" and states["video"] == "enabled",
                )
                out.seek(0)
                result = json.load(out)
            if result["status"] != "passed":
                raise Blocked("check returned " + result["status"])
            evidence = {
                "project": project,
                "job": request,
                "target": "local synthetic fixture",
                "feature": feature,
                "result": result,
                "configuration": config,
            }
            path = self.state / f"{project}.{request}.{feature}.json"
            temp = path.with_suffix(".tmp")
            temp.write_text(json.dumps(evidence))
            temp.replace(path)
            return evidence

    def worker(self, project, request, role):
        policy, _, _ = self.policy(project, role)
        with self.lock(project, request), self.db() as db:
            job = db.execute(
                "select * from job where project=? and id=?", (project, request)
            ).fetchone()
            if not job or job["state"] in ("completed", "allocating"):
                raise Blocked("job unavailable")
            manifest = read(HERE / "manifest.json")[role]
            patch = (
                git(job["tree"], "diff", "--no-ext-diff", job["base"], "HEAD")
                if role == "review"
                else ""
            )
            if len(patch) > 60000:
                raise Blocked("split patch for review")
            prompt = json.dumps(
                {
                    "contract": manifest["contract"],
                    "task": job["task"],
                    "base": job["base"],
                    "patch": patch,
                }
            )
            fingerprint = hashlib.sha256(prompt.encode()).hexdigest()
            artifact = self.state / f"{project}.{request}.{role}.{fingerprint}.json"
            if self.effective(db, project, role)["features"][role] != "enabled":
                raise Blocked("role disabled or stopped")
            if artifact.exists():
                return read(artifact)
            previous = db.execute(
                "select count(*) from event where project=? and id=? and kind=? and detail=?",
                (project, request, role, fingerprint),
            ).fetchone()[0]
            if previous >= policy["limits"]["attempts"]:
                raise Blocked("attempt limit reached; inspect evidence")
            db.execute(
                "insert into event(project,id,kind,detail) values(?,?,?,?)",
                (project, request, role, fingerprint),
            )
            db.commit()
            # The model receives a bounded text snapshot in an empty directory. No project config
            # or scripts execute. Only trusted maintainers run this host adapter.
            with (
                tempfile.TemporaryDirectory() as cwd,
                tempfile.TemporaryFile() as out,
                tempfile.TemporaryFile() as source,
            ):
                source.write(prompt.encode())
                source.seek(0)
                cmd = [
                    "codex",
                    "exec",
                    "--ignore-user-config",
                    "--ignore-rules",
                    "--ephemeral",
                    "--skip-git-repo-check",
                    "-s",
                    "read-only",
                    "-c",
                    'approval_policy="never"',
                ]
                for feature in [
                    "apps",
                    "plugins",
                    "shell_tool",
                    "multi_agent",
                    "in_app_browser",
                ]:
                    cmd.extend(["--disable", feature])
                cmd.extend(["--json", "-"])
                self.supervise(
                    project,
                    request,
                    role,
                    cmd,
                    cwd,
                    source,
                    out,
                    policy["limits"]["codex_seconds"],
                )
                out.seek(0)
                session = None
                messages = []
                completed = False
                for line in out:
                    event = json.loads(line)
                    if event["type"] == "thread.started":
                        session = event["thread_id"]
                    if (
                        event["type"] == "item.completed"
                        and event["item"]["type"] == "agent_message"
                    ):
                        messages.append(event["item"]["text"])
                    if event["type"] == "turn.completed":
                        completed = True
                if not (session and completed and messages):
                    raise Blocked("incomplete Codex event stream")
                result = {
                    "job": request,
                    "role": role,
                    "thread": session,
                    "input_sha256": fingerprint,
                    "revision": git(job["tree"], "rev-parse", "HEAD"),
                    "output": messages[-1],
                }
                temp = artifact.with_suffix(".tmp")
                temp.write_text(json.dumps(result))
                temp.replace(artifact)
                return result

    def supervise(
        self,
        project,
        request,
        feature,
        cmd,
        cwd,
        source,
        out,
        seconds,
        watch_video=False,
    ):
        with self.db() as db:
            db.execute("begin immediate")
            if self.effective(db, project, feature)["features"][feature] != "enabled":
                raise Blocked("dispatch stopped")
            process = subprocess.Popen(
                [
                    "prlimit",
                    "--fsize=16777216:16777216",
                    "--",
                    "timeout",
                    "--kill-after=2",
                    str(seconds),
                    *cmd,
                ],
                cwd=cwd,
                stdin=source,
                stdout=out,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            db.execute(
                "update job set state='running' where project=? and id=?",
                (project, request),
            )
        end = time.monotonic() + seconds
        status = "failed"
        try:
            while process.poll() is None:
                with self.db() as db:
                    states = self.effective(db, project, feature)["features"]
                    if states[feature] != "enabled" or (
                        watch_video and states["video"] != "enabled"
                    ):
                        status = "stopped"
                        raise Blocked("managed step stopped")
                if time.monotonic() >= end:
                    raise Blocked("managed step timed out")
                time.sleep(0.15)
            if process.returncode:
                raise Blocked(f"managed step exited {process.returncode}")
            status = "accepted"
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=2)
            with self.db() as db:
                db.execute(
                    "update job set state=? where project=? and id=?",
                    (status, project, request),
                )
                db.execute(
                    "insert into event(project,id,kind,detail) values(?,?,?,?)",
                    (project, request, feature, status),
                )


def main():
    args = argparse.ArgumentParser()
    args.add_argument(
        "action",
        choices=[
            "quality",
            "start",
            "status",
            "effective",
            "plan",
            "review",
            "stop",
            "resume",
            "checkpoint",
        ],
    )
    args.add_argument("project")
    args.add_argument("id", nargs="?", default="*")
    args.add_argument("text", nargs="?", default="")
    args.add_argument("--depends", action="append", default=[])
    a = args.parse_args()
    identity = subprocess.check_output(
        ["gh", "api", "--hostname", "github.com", "user", "--jq", ".id"],
        text=True,
        timeout=20,
    ).strip()
    c = Control(
        Path(os.environ["NEO_CONFIG"]),
        Path(os.environ["NEO_STATE"]).resolve(),
        read(Path(os.environ["NEO_CHECKOUTS"])),
        "github:" + identity,
    )
    if a.action == "quality":
        result = c.quality(a.project, a.id, a.text)
    elif a.action == "start":
        result = c.start(a.project, a.id, a.text, a.depends)
    elif a.action in ("stop", "resume"):
        result = c.switch(a.project, a.id, a.action == "stop")
    elif a.action == "checkpoint":
        result = c.checkpoint(a.project, a.id, a.text)
    elif a.action in ("plan", "review"):
        result = c.worker(a.project, a.id, a.action)
    else:
        with c.db() as db:
            result = c.effective(db, a.project)
            if a.action == "status":
                result["jobs"] = [
                    dict(row)
                    for row in db.execute(
                        "select * from job where project=?", (a.project,)
                    )
                ]
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (
        ValueError,
        KeyError,
        OSError,
        sqlite3.Error,
        subprocess.SubprocessError,
    ) as exc:
        print("blocked:", exc, file=sys.stderr)
        sys.exit(1)
