"""Trusted single-host controller. Generated extensions never execute in this process."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing, contextmanager
from pathlib import Path

SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,62}\Z")
HERE = Path(__file__).resolve().parent
# Isolated-mode CLI imports adapters only from this trusted installation.
sys.path.insert(0, str(HERE))
import hosts
from guidance import role_guidance
import selection


class Blocked(ValueError):
    pass


def slug(value):
    if not SLUG.fullmatch(value):
        raise Blocked("expected a lowercase project or request ID")
    return value


def git(repo, *args, env=None, timeout=15):
    return subprocess.check_output(
        ["git", "-C", repo, *args],
        env=env, text=True,
        timeout=timeout,
    ).strip()


def read(path):
    return json.loads(path.read_text())


def worker_seconds(policy):
    limits = policy["limits"]
    return (
        limits["worker_seconds"]
        if "worker_seconds" in limits
        else limits["codex_seconds"]
    )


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
    if not 1 <= policy["writer_limit"] <= 8 or not 1 <= worker_seconds(policy) <= 300:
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
    if "runtime" in policy:
        hosts.validate(policy["runtime"], policy["principals"])
    if "selection" in policy:
        selection.model(policy, features)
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
            db.executescript(selection.SCHEMA)

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.state / "jobs.db", timeout=20)) as db:
            db.row_factory = sqlite3.Row
            with db:
                yield db

    def selection_review(self, payload, proposer, guard):
        """Use the independently authorized read-only reviewer from this installed runtime."""
        policy, _, _ = self.policy(payload["project"], "feature-select")
        if not selection.allowed(policy, "feature-attest", "role:codex-matrix-review"):
            return None
        from matrix_reviewer import independent_review

        return independent_review(self, payload, proposer, guard)

    def policy(self, project, action):
        policy, features, flags = load_policy(self.config, project)
        if action not in policy["principals"].get(self.principal, []):
            raise Blocked(
                f"{self.principal} lacks {action} on {project} in {policy['environment']}"
            )
        return policy, features, flags

    def effective(self, db, project, action="status"):
        policy, catalog, flags = self.policy(project, action)
        current = selection.active(db, project, policy["environment"])
        unverified = set()
        if current and "selection" in policy:
            choices = json.loads(current["choices"])
            if (
                selection.freshness(
                    self, policy, catalog, flags, choices, current["fingerprint"]
                )
                != "current"
            ):
                unverified = {k for k in choices if choices[k] != flags.get(k)}
        flags = selection.active_flags(db, policy, flags)
        return self.resolve_effective(db, project, policy, catalog, flags, unverified)

    def job_effective(self, db, project, request, action):
        policy, catalog, flags = self.policy(project, action)
        pin = db.execute(
            "SELECT flags FROM job_preferences WHERE project=? AND job=?",
            (project, request),
        ).fetchone()
        if pin:
            saved = json.loads(pin["flags"])
            flags.update(
                {
                    k: saved[k]
                    for k in policy.get("selection", {}).get("features", [])
                    if k in saved
                }
            )
        return self.resolve_effective(db, project, policy, catalog, flags)

    def resolve_effective(self, db, project, policy, catalog, flags, unverified=()):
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
            if key in unverified:
                return "blocked"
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
        routes = {}
        runtime = policy.get("runtime")
        for role in ("plan", "review"):
            name = runtime["roles"][role] if runtime else "codex-default"
            profile = runtime["profiles"][name] if runtime else hosts.LEGACY
            routes[role] = {"profile": name, **profile}
        return {
            "project": project,
            "environment": policy["environment"],
            "text_workers": routes,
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
        with self.lock(project, request) as job_lock:
            # Slow Git and checkout hooks must never monopolize the stop database.
            with self.db() as db:
                existing = db.execute(
                    "select * from job where project=? and id=?", (project, request)
                ).fetchone()
            if existing:
                if (existing["task"], existing["deps"], existing["principal"]) != (
                    task,
                    json.dumps(deps),
                    self.principal,
                ):
                    raise Blocked("request ID reused for different intent")
                if existing["state"] != "allocating":
                    return dict(existing)
                base = existing["base"]
            else:
                if "selection" in policy:
                    selection.ensure_dispatch(self, project)
                base = git(
                    repo,
                    "rev-parse",
                    "--verify",
                    "refs/remotes/origin/" + policy["branch"] + "^{commit}",
                )
                if tree.exists() or git(repo, "branch", "--list", branch):
                    raise Blocked("task path or branch already occupied")
                with self.db() as db:
                    db.execute("begin immediate")
                    flags = self.effective(db, project, "start")["features"]
                    if flags["dispatch"] != "enabled":
                        raise Blocked("dispatch " + flags["dispatch"])
                    live_policy, _, defaults = self.policy(project, "start")
                    if live_policy != policy:
                        raise Blocked("dispatch policy changed before reservation")
                    current = selection.active(db, project, policy["environment"])
                    if current:
                        receipt = db.execute(
                            "SELECT identity FROM matrix_receipt WHERE fingerprint=?",
                            (current["fingerprint"],),
                        ).fetchone()
                        if not receipt or json.loads(receipt[0])["revision"] != base:
                            raise Blocked(
                                "dispatch base differs from the tested selection"
                            )
                        if any(
                            flags.get(k) == "blocked"
                            for k in json.loads(current["choices"])
                        ):
                            raise Blocked("active selection lacks current evidence")
                    pin = selection.active_flags(db, policy, defaults)
                    db.execute(
                        "INSERT INTO job_preferences VALUES(?,?,?)",
                        (project, request, selection.encode(pin)),
                    )
                    for dep in deps:
                        row = db.execute(
                            "select state from job where project=? and id=?",
                            (project, slug(dep)),
                        ).fetchone()
                        if not row or row[0] != "completed":
                            raise Blocked("unresolved dependency " + dep)
                    active = db.execute(
                        "select count(*) from job where project=? and state!='completed'",
                        (project,),
                    ).fetchone()[0]
                    limit = (
                        policy["writer_limit"] if flags["parallel"] == "enabled" else 1
                    )
                    if active >= limit:
                        raise Blocked("writer slots occupied")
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
            if not tree.exists():
                tree.parent.mkdir(parents=True, exist_ok=True)
                with self.allocation_lock(repo, project) as allocation_lock:
                    with self.db() as db:
                        db.execute("begin immediate")
                        if (
                            self.effective(db, project, "start")["features"]["dispatch"]
                            != "enabled"
                        ):
                            raise Blocked("dispatch stopped")
                        self.begin_attempt(
                            db, project, request, "allocate", base, policy
                        )
                        # Commit the dispatch boundary immediately after spawn; checkout is interrupt-bounded.
                        process = subprocess.Popen(
                            [
                                "timeout",
                                "--kill-after=1",
                                "15",
                                "git",
                                "-C",
                                repo,
                                "worktree",
                                "add",
                                "-b",
                                branch,
                                str(tree),
                                base,
                            ],
                            stdout=subprocess.DEVNULL,
                            start_new_session=True,
                            pass_fds=(job_lock, allocation_lock),
                        )
                    try:
                        if process.wait(timeout=17):
                            raise Blocked(
                                "checkout failed; inspect the reserved worktree"
                            )
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait()
                        raise Blocked(
                            "checkout timed out; inspect the reserved worktree"
                        )
            if (
                git(tree, "rev-parse", "--path-format=absolute", "--git-common-dir")
                != git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
                or git(tree, "branch", "--show-current") != branch
                or git(tree, "rev-parse", "HEAD") != base
            ):
                raise Blocked("worktree identity mismatch during allocation")
            with self.db() as db:
                db.execute("begin immediate")
                if (
                    self.effective(db, project, "start")["features"]["dispatch"]
                    != "enabled"
                ):
                    raise Blocked("dispatch stopped; reservation retained for resume")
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
    def allocation_lock(self, repo, project):
        common = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
        key = hashlib.sha256(os.fsencode(common)).hexdigest()
        with (self.state / ("allocation." + key + ".lock")).open("a") as lock:
            deadline = time.monotonic() + 17
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    with self.db() as db:
                        if (
                            self.effective(db, project, "start")["features"]["dispatch"]
                            != "enabled"
                        ):
                            raise Blocked("dispatch stopped")
                    if time.monotonic() >= deadline:
                        raise Blocked("allocation busy; retry the same request ID")
                    time.sleep(0.05)
            yield lock.fileno()

    def source_revision(self, project, job, clean=False, git_env=None, git_budget=None):
        policy, _, _ = load_policy(self.config, project)
        repo = Path(self.repos[project]).resolve()
        tree = Path(job["tree"])
        def inspect(repo, *args):
            return git(repo, *args, env=git_env, timeout=git_budget() if git_budget else 15)

        if (
            job["origin"] != policy["repository"]
            or inspect(repo, "remote", "get-url", "origin") != job["origin"]
            or Path(inspect(tree, "rev-parse", "--show-toplevel")).resolve()
            != tree.resolve()
            or inspect(tree, "rev-parse", "--path-format=absolute", "--git-common-dir")
            != inspect(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
            or inspect(tree, "branch", "--show-current") != job["branch"]
        ):
            raise Blocked("job worktree identity changed")
        revision = inspect(tree, "rev-parse", "HEAD")
        if inspect(tree, "merge-base", job["base"], revision) != job["base"]:
            raise Blocked("job revision diverged from its base")
        if clean and inspect(tree, "status", "--porcelain"):
            raise Blocked("review requires a clean, committed worktree")
        return revision

    @contextmanager
    def lock(self, project, request):
        with (self.state / (slug(project) + "." + slug(request) + ".lock")).open(
            "a"
        ) as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise Blocked("job busy; retry the same request ID") from exc
            yield lock.fileno()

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

    def evaluation(self, action, project, request, suite, **options):
        sys.path.insert(0, str(HERE.parent / "quality"))
        try:
            if action.startswith("bench-"):
                from evaluations.benchmark_job import command
            else:
                from evaluations.job import command
        finally:
            sys.path.pop(0)
        return command(self, action, project, request, suite, **options)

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
        with self.lock(project, request) as job_lock, self.db() as db:
            row = db.execute(
                "select * from job where project=? and id=?", (project, request)
            ).fetchone()
            if not row or row["state"] in ("allocating", "completed"):
                raise Blocked("job unavailable")
            config = self.job_effective(db, project, request, feature)
            states = config["features"]
            if states[feature] != "enabled":
                raise Blocked(feature + " " + states[feature])
            if feature == "pairwise":
                # The versioned model includes real browser-and-video cases.
                self.policy(project, "browser")
                for required in ("browser", "video"):
                    if states[required] != "enabled":
                        raise Blocked(
                            "pairwise requires " + required + " " + states[required]
                        )
            revision = self.source_revision(project, row)
            adapter = HERE.parent / "quality"
            sources = sorted(
                [
                    *adapter.glob("*.py"),
                    adapter / "model.json",
                    adapter / "cases.json",
                    adapter / "requirements.txt",
                ]
            )
            source_hash = hashlib.sha256()
            for file in sources:
                source_hash.update(
                    file.name.encode() + b"\0" + file.read_bytes() + b"\0"
                )
            identity = {
                "project": project,
                "job": request,
                "feature": feature,
                "configuration": config,
                "revision": revision,
                "adapter_sha256": source_hash.hexdigest(),
            }
            fingerprint = hashlib.sha256(
                json.dumps(identity, sort_keys=True).encode()
            ).hexdigest()
            prefix = self.state / f"{project}.{request}.{feature}.{fingerprint}"
            receipt = Path(str(prefix) + ".json")
            if receipt.exists():
                return read(receipt)
            attempt = self.begin_attempt(
                db, project, request, feature, fingerprint, policy
            )
            db.commit()
            store = self.state / "artifacts" / project / request
            args = [
                sys.executable,
                str(adapter / "quality.py"),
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
                try:
                    self.supervise(
                        project,
                        request,
                        feature,
                        args,
                        self.state,
                        subprocess.DEVNULL,
                        out,
                        90,
                        watch_video=feature == "pairwise"
                        or (feature == "browser" and states["video"] == "enabled"),
                        job_lock=job_lock,
                    )
                    out.seek(0)
                    result = json.load(out)
                    if result["status"] != "passed":
                        raise Blocked("check returned " + result["status"])
                    if self.source_revision(project, row) != revision:
                        raise Blocked("job revision changed during check")
                except (
                    Blocked,
                    KeyError,
                    ValueError,
                    OSError,
                    subprocess.SubprocessError,
                ) as error:
                    out.seek(0)
                    try:
                        result = json.load(out)
                    except (ValueError, UnicodeError):
                        result = {"status": "error"}
                    failure = {
                        **identity,
                        "attempt": attempt,
                        "result": result,
                        "reason": str(error),
                    }
                    path = Path(str(prefix) + f".{attempt}.failure.json")
                    self.save(path, failure)
                    self.failed_evidence(db, project, request, feature, path)
                    raise
            evidence = {
                **identity,
                "target": "local synthetic fixture",
                "result": result,
            }
            self.save(receipt, evidence)
            self.save(self.state / f"{project}.{request}.{feature}.json", evidence)
            return evidence

    def save(self, path, payload):
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(payload))
        temp.replace(path)

    def begin_attempt(self, db, project, request, role, fingerprint, policy):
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
        db.execute(
            "update job set attempts=attempts+1 where project=? and id=?",
            (project, request),
        )
        return previous + 1

    def worker(self, project, request, role):
        policy, _, _ = self.policy(project, role)
        name, profile = hosts.select(policy, self.principal, role)
        host = hosts.adapter(profile["host"])

        def authorized():
            live, _, _ = self.policy(project, role)
            if hosts.select(live, self.principal, role) != (name, profile):
                return False
            if guidance:
                with self.db() as live_db:
                    flags = self.job_effective(live_db, project, request, role)["features"]
                return all(flags[key] == "enabled" for key in guidance)
            return True

        with self.lock(project, request) as job_lock, self.db() as db:
            job = db.execute(
                "select * from job where project=? and id=?", (project, request)
            ).fetchone()
            if not job or job["state"] in ("completed", "allocating"):
                raise Blocked("job unavailable")
            manifest = read(HERE / "manifest.json")[role]
            revision = self.source_revision(project, job, clean=role == "review")
            patch = (
                git(job["tree"], "diff", "--no-ext-diff", job["base"], revision)
                if role == "review"
                else ""
            )
            if len(patch) > 60000:
                raise Blocked("split patch for review")
            routes = policy["settings"].get("role_guidance", {})
            guidance = {}
            if routes:
                flags = self.job_effective(db, project, request, role)["features"]
                guidance = role_guidance(self.config.parent, routes, flags, role)
            prompt = json.dumps(
                {
                    "contract": manifest["contract"],
                    "task": job["task"],
                    "base": job["base"],
                    "revision": revision,
                    "patch": patch,
                    **({"optional_guidance": guidance} if guidance else {}),
                }
            )
            identity = json.dumps(
                {
                    "prompt": prompt,
                    "profile": name,
                    "route": profile,
                    "adapter_version": 1,
                },
                sort_keys=True,
            )
            fingerprint = hashlib.sha256(identity.encode()).hexdigest()
            artifact = self.state / f"{project}.{request}.{role}.{fingerprint}.json"
            if (
                self.job_effective(db, project, request, role)["features"][role]
                != "enabled"
            ):
                raise Blocked("role disabled or stopped")
            if artifact.exists():
                return read(artifact)
            attempt = self.begin_attempt(
                db, project, request, role, fingerprint, policy
            )
            db.commit()
            # The model receives a bounded text snapshot in an empty directory. No project config
            # or scripts execute. Only trusted maintainers run this host adapter.
            with (
                self.record_worker_failure(
                    db, project, request, role, revision, artifact, attempt
                ),
                tempfile.TemporaryDirectory() as cwd,
                tempfile.TemporaryFile() as out,
                tempfile.TemporaryFile() as source,
            ):
                source.write(prompt.encode())
                source.seek(0)
                cmd = host.command(profile, cwd)
                self.supervise(
                    project,
                    request,
                    role,
                    cmd,
                    cwd,
                    source,
                    out,
                    worker_seconds(policy),
                    job_lock=job_lock,
                    authorized=authorized,
                )
                out.seek(0)
                answer = host.result(out)
                if not authorized():
                    raise Blocked("runtime route changed during execution")
                if (
                    self.source_revision(project, job, clean=role == "review")
                    != revision
                ):
                    raise Blocked("job revision changed during " + role)
                result = {
                    "job": request,
                    "role": role,
                    "profile": name,
                    "runtime": profile,
                    **answer,
                    **({"guidance": {k: v["sha256"] for k, v in guidance.items()}} if guidance else {}),
                    "input_sha256": fingerprint,
                    "revision": revision,
                }
                temp = artifact.with_suffix(".tmp")
                temp.write_text(json.dumps(result))
                temp.replace(artifact)
                return result

    @contextmanager
    def record_worker_failure(
        self, db, project, request, role, revision, artifact, attempt
    ):
        try:
            yield
        except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
            path = artifact.with_suffix(f".{attempt}.failure.json")
            self.save(
                path,
                {
                    "status": "failed",
                    "job": request,
                    "role": role,
                    "revision": revision,
                    "attempt": attempt,
                    "reason": str(error)[:512],
                },
            )
            self.failed_evidence(db, project, request, role, path)
            raise

    def failed_evidence(self, db, project, request, role, path):
        db.execute(
            "update job set state='failed' where project=? and id=? and state!='stopped'",
            (project, request),
        )
        db.execute(
            "insert into event(project,id,kind,detail) values(?,?,?,?)",
            (project, request, role, str(path)),
        )
        db.commit()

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
        job_lock=None,
        authorized=None,
    ):
        with self.db() as db:
            db.execute("begin immediate")
            states = self.job_effective(db, project, request, feature)["features"]
            if states[feature] != "enabled" or (
                watch_video and states["video"] != "enabled"
            ):
                raise Blocked("dispatch stopped")
            if feature == "pairwise":
                self.policy(project, "browser")
            if authorized is not None and not authorized():
                raise Blocked("runtime route revoked")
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
                pass_fds=(job_lock,) if job_lock is not None else (),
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
                    if authorized is not None and not authorized():
                        raise Blocked("runtime route revoked")
                    states = self.job_effective(db, project, request, feature)[
                        "features"
                    ]
                    if feature == "pairwise":
                        self.policy(project, "browser")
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
            "feature-review",
            "feature-history",
            "feature-select",
            "feature-retry",
            "feature-attest",
            "feature-recover",
            "quality",
            "bench-run", "bench-history", "bench-report", "bench-blind",
            "eval-run",
            "eval-status",
            "eval-gate",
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
    args.add_argument("--left")
    args.add_argument("--right")
    args.add_argument("--delivery")
    args.add_argument("--live", action="store_true")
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
    if a.action == "feature-review":
        result = selection.checklist(c, a.project)
    elif a.action == "feature-history":
        result = selection.history(c, a.project)
    elif a.action == "feature-select":
        result = selection.select(c, a.project, a.id, json.loads(a.text))
    elif a.action == "feature-retry":
        result = selection.select(c, a.project, a.id)
    elif a.action == "feature-recover":
        result = selection.recover(c, a.project, a.id, a.text)
    elif a.action == "feature-attest":
        result = selection.attest(c, a.project, a.id, a.text)
    elif a.action.startswith("bench-"):
        result = c.evaluation(a.action, a.project, a.id, a.text, delivery=a.delivery, live=a.live, left=a.left, right=a.right)
    elif a.action in {"eval-run", "eval-status", "eval-gate"}:
        result = c.evaluation(a.action, a.project, a.id, a.text)
    elif a.action == "quality":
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
                if "selection" in c.policy(a.project, "status")[0]:
                    result["feature_review"] = selection.checklist(c, a.project)
                result["jobs"] = [
                    dict(row)
                    for row in db.execute(
                        "select * from job where project=?", (a.project,)
                    )
                ]
    print(json.dumps(result, indent=2))
    if a.action == "bench-run" and result.get("status") != "measured":
        raise SystemExit(1)
    if a.action == "eval-gate" and result.get("gate") != "passed":
        raise SystemExit(1)
    if a.action == "eval-run" and result.get("status") != "passed":
        raise SystemExit(1)
    if (
        a.action in ("feature-select", "feature-retry")
        and result["request"]["status"] != "active"
    ):
        raise SystemExit(1)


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
