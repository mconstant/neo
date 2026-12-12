"""Persist reviewed preferences separately from permissions, check receipts and emergency stops."""

import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import re
import signal
import subprocess
import sys
import tempfile
import time


SCHEMA = """
CREATE TABLE IF NOT EXISTS preference(
  id INTEGER PRIMARY KEY, project TEXT, environment TEXT, principal TEXT, choices TEXT,
  status TEXT, reason TEXT DEFAULT '', fingerprint TEXT, created DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS preference_scope ON preference(project, environment, id);
CREATE TABLE IF NOT EXISTS activation(
  project TEXT, environment TEXT, id INTEGER, fingerprint TEXT,
  PRIMARY KEY(project, environment));
CREATE TABLE IF NOT EXISTS matrix_receipt(
  fingerprint TEXT PRIMARY KEY, identity TEXT, report TEXT, at DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS matrix_review(
  fingerprint TEXT PRIMARY KEY, reviewer TEXT, evidence TEXT, at DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS job_preferences(
  project TEXT, job TEXT, flags TEXT, PRIMARY KEY(project, job));
"""


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def digest(obj):
    return hashlib.sha256(encode(obj).encode()).hexdigest()


def allowed(policy, action, principal):
    return action in policy["principals"].get(principal, [])


def model(policy, catalog):
    spec = policy.get("selection")
    if not isinstance(spec, dict):
        raise ValueError("no feature checklist for this project")
    keys = spec["features"]
    if (
        not isinstance(keys, list)
        or not keys
        or len(keys) != len(set(keys))
        or set(keys) - catalog.keys()
    ):
        raise ValueError("invalid selectable features")
    if (
        not isinstance(spec["gates"], list)
        or not spec["gates"]
        or not all(isinstance(g, str) and g for g in spec["gates"])
    ):
        raise ValueError("selection requires named behavioral gates")
    if "recovery_compatibility" in spec and not re.fullmatch(
        "[a-zA-Z0-9._-]{1,80}", spec["recovery_compatibility"]
    ):
        raise ValueError("invalid selection recovery compatibility identifier")
    if not re.fullmatch("[0-9a-f]{64}", spec["driver_sha256"]):
        raise ValueError("selection requires a pinned validator")
    if any(type(catalog[k].get("stateful", False)) is not bool for k in keys):
        raise ValueError("stateful must be a boolean in the feature catalog")
    return spec


def latest(db, project, env):
    return db.execute(
        "SELECT * FROM preference WHERE project=? AND environment=? ORDER BY id DESC LIMIT 1",
        (project, env),
    ).fetchone()


def active(db, project, env):
    return db.execute(
        "SELECT p.choices,a.fingerprint,p.id FROM activation a JOIN preference p ON p.id=a.id "
        "WHERE a.project=? AND a.environment=?",
        (project, env),
    ).fetchone()


def active_flags(db, policy, defaults):
    current = active(db, policy["project"], policy["environment"])
    selectable = policy.get("selection", {}).get("features", [])
    if current:
        defaults.update(
            {k: v for k, v in json.loads(current["choices"]).items() if k in selectable}
        )
    return defaults


def conflict(catalog, flags):
    for key, on in flags.items():
        if not on:
            continue
        feature = catalog[key]
        for other in feature.get("conflicts", []):
            if flags[other]:
                raise ValueError(
                    f"{key} conflicts with {other}. Keep {key} off or keep {other} off."
                )
        for dep in feature["requires"]:
            # Recording is a dormant preference while browser testing is off.
            if not flags[dep] and (key, dep) != ("video", "browser"):
                raise ValueError(
                    f"{key} requires {dep}. Enable {dep} or keep {key} off."
                )


def freshness(ctrl, policy, catalog, flags, choices, fingerprint):
    if not fingerprint:
        return "untested"
    try:
        current, _ = identity(ctrl, policy, catalog, flags, choices)
    except (
        OSError,
        KeyError,
        ValueError,
        metadata.PackageNotFoundError,
        subprocess.SubprocessError,
    ):
        return "unavailable"
    return "current" if current["fingerprint"] == fingerprint else "stale"


def checklist(ctrl, project):
    policy, catalog, defaults = ctrl.policy(project, "status")
    spec = model(policy, catalog)
    env = policy["environment"]
    with ctrl.db() as db:
        row = latest(db, project, env)
        saved = json.loads(row["choices"]) if row else {}
        running = active_flags(db, policy, defaults.copy())
        result = {
            "project": project,
            "environment": env,
            "needs_review": sorted(set(spec["features"]) - saved.keys()),
            "choices": {
                k: {
                    "chosen": saved.get(k),
                    "description": catalog[k].get("description", catalog[k].get("evidence")),
                    "active": running[k],
                    "default": defaults[k],
                    "off": catalog[k].get("off"),
                    "requires": catalog[k]["requires"],
                    "conflicts": catalog[k].get("conflicts", []),
                }
                for k in spec["features"]
            },
            "request": dict(row) if row else None,
        }
        if row and row["fingerprint"]:
            receipt = db.execute(
                "SELECT report FROM matrix_receipt WHERE fingerprint=?",
                (row["fingerprint"],),
            ).fetchone()
            current = active(db, project, env)
            result["verified_receipt"] = json.loads(receipt[0]) if receipt else None
            result["active_fingerprint"] = current["fingerprint"] if current else None
            result["evidence_currency"] = freshness(
                ctrl, policy, catalog, defaults, saved, row["fingerprint"]
            )
            result["tested_current_selection"] = bool(
                receipt and result["evidence_currency"] == "current"
            )
            history = db.execute(
                "SELECT detail FROM event WHERE project=? AND id=? AND kind='selection-blocked' "
                "ORDER BY rowid DESC LIMIT 1",
                (project, row["id"]),
            ).fetchone()
            if row["status"] == "blocked" and history:
                blocked_report = json.loads(history[0])
                if blocked_report["fingerprint"] == row["fingerprint"]:
                    result["blocked_report"] = blocked_report
            if current:
                result["active_evidence_currency"] = freshness(
                    ctrl,
                    policy,
                    catalog,
                    defaults,
                    json.loads(current["choices"]),
                    current["fingerprint"],
                )
        return result


def history(ctrl, project):
    policy, _, _ = ctrl.policy(project, "status")
    environment = policy["environment"]
    with ctrl.db() as db:
        rows = db.execute(
            "SELECT id, principal, environment, created, status, reason, choices, fingerprint FROM preference "
            "WHERE project=? AND environment=? ORDER BY id DESC LIMIT 100", (project, environment),
        )
        requests = [{**dict(row), "choices": json.loads(row["choices"])} for row in rows]
        events = db.execute(
            "SELECT e.id, e.at, e.kind, e.detail FROM event e JOIN preference p ON p.id=e.id "
            "WHERE p.project=? AND p.environment=? AND e.project=p.project "
            "AND e.kind IN ('feature-activated','feature-reviewed','feature-recovered','selection-blocked') "
            "ORDER BY e.rowid DESC LIMIT 100", (project, environment),
        )
        return {"project": project, "environment": environment, "requests": requests,
                "events": [dict(row) for row in events]}


def identity(ctrl, policy, catalog, flags, choices):
    # Source identity comes from the operator-bound checkout. The driver tests the immutable
    # Git object, never an uncommitted working directory.
    project = policy["project"]
    checkout = Path(ctrl.repos[project]).resolve()

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", checkout, *args], text=True, timeout=8
        ).strip()

    if git("remote", "get-url", "origin") != policy["repository"]:
        raise ValueError("checkout origin differs from registered project")
    spec = model(policy, catalog)
    driver = ctrl.config.resolve().parent / "pilot" / "validate.py"
    if hashlib.sha256(driver.read_bytes()).hexdigest() != spec["driver_sha256"]:
        raise ValueError("installed validation driver differs from policy pin")
    full = {**flags, **{k: v for k, v in choices.items() if k in spec["features"]}}
    conflict(catalog, full)
    # A validator may use other installed host modules or vendored assets. Bind the installed
    # trees, including optional additions, without depending on a .git directory in snapshots.
    # Versioned settings carry any external data or remote-service revision pins.
    neo_root = Path(__file__).resolve().parents[2]
    roots = [(neo_root / "adapters", "neo"), (driver.parent, "pilot")]
    sealed = hashlib.sha256()
    for root, prefix in roots:
        for path in sorted(root.rglob("*")):
            if (
                path.is_file()
                and "__pycache__" not in path.parts
                and path.suffix != ".pyc"
            ):
                sealed.update(encode([prefix, str(path.relative_to(root))]).encode())
                sealed.update(hashlib.sha256(path.read_bytes()).digest())
    tools = {"python": platform.python_version(), "platform": platform.platform()}
    for name in spec.get("tools", []):
        if name == "behave":
            tools[name] = metadata.version(name)
        elif name in ("codex", "git"):
            tools[name] = subprocess.check_output(
                [name, "--version"],
                env={"PATH": "/usr/local/bin:/usr/bin:/bin"},
                text=True,
                timeout=5,
            ).strip()
        else:
            raise ValueError("unsupported selection runtime " + name)
    state_cycles = sorted(k for k in spec["features"] if catalog[k].get("stateful"))
    payload = {
        "state_cycles": state_cycles,
        "project": project,
        "repository": policy["repository"],
        "environment": policy["environment"],
        "revision": git(
            "rev-parse",
            "--verify",
            "refs/remotes/origin/" + policy["branch"] + "^{commit}",
        ),
        "runtimes": tools,
        "requested_choices": {name: full[name] for name in spec["features"]},
        "gate_policy": {"project_required": policy["required_gates"], "selection_required": spec["gates"]},
        "selection_features": sorted(spec["features"]),
        "flags": full,
        "settings": policy["settings"],
        "gates": sorted(
            set(policy["required_gates"])
            | set(spec["gates"])
            | {"state-cycle:" + k for k in state_cycles}
        ),
        "policy_sha256": digest(policy),
        "catalog_sha256": digest(catalog),
        "installed_sha256": sealed.hexdigest(),
    }
    return {
        **payload,
        "fingerprint": digest(payload),
        "checkout": str(checkout),
        "neo_root": str(Path(__file__).resolve().parents[2]),
    }, driver


def ensure_unstopped(db, payload):
    relevant = (
        {k for k, v in payload["flags"].items() if v}
        | set(payload["selection_features"])
        | {"*", "dispatch"}
    )
    for row in db.execute(
        "SELECT feature FROM stop WHERE project IN (?, '*')", (payload["project"],)
    ):
        if row[0] in relevant:
            raise ValueError("selection validation interrupted by emergency stop")


def run_driver(driver, payload, guard, seconds):
    with (
        tempfile.TemporaryDirectory() as tmp,
        tempfile.TemporaryFile() as inp,
        tempfile.TemporaryFile() as out,
    ):
        inp.write(encode(payload).encode())
        inp.seek(0)
        process = subprocess.Popen(
            [
                "prlimit",
                "--fsize=16777216:16777216",
                "--",
                "timeout",
                "--kill-after=1",
                str(seconds),
                sys.executable,
                "-I",
                "-B",
                str(driver),
            ],
            stdin=inp,
            stdout=out,
            stderr=subprocess.DEVNULL,
            cwd=tmp,
            env={
                "HOME": tmp,
                "TMPDIR": tmp,
                "PATH": "/usr/local/bin:/usr/bin:/bin",
                "LC_ALL": "C.UTF-8",
            },
            start_new_session=True,
        )
        deadline = time.monotonic() + seconds
        try:
            while process.poll() is None:
                guard()
                if time.monotonic() >= deadline:
                    raise ValueError("validation timed out")
                time.sleep(0.1)
            if process.returncode:
                raise ValueError(
                    f"validation driver failed with exit {process.returncode}"
                )
            if out.tell() > 1024 * 1024:
                raise ValueError("validation report exceeds one MiB")
            out.seek(0)
            report = json.load(out)
            if (
                not isinstance(report, dict)
                or report.get("fingerprint") != payload["fingerprint"]
                or not isinstance(report.get("gates"), dict)
                or set(report["gates"]) != set(payload["gates"])
                or not isinstance(report.get("evidence"), dict)
                or not report["evidence"]
            ):
                raise ValueError("incomplete or mismatched exact-selection evidence")
            for feature in payload["state_cycles"]:
                gate = "state-cycle:" + feature
                if report["gates"][gate] == "passed":
                    verify_cycle(feature, report["evidence"].get(gate))
            return report
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=2)


def verify_cycle(feature, observations):
    """The trusted project driver records observed data digests after each mode transition."""
    if (
        not isinstance(observations, list)
        or len(observations) != 4
        or not all(isinstance(o, dict) for o in observations)
        or any(
            o.get("enabled") is not enabled
            for o, enabled in zip(observations, (False, True, False, True))
        )
    ):
        raise ValueError("missing off/on/off/on observations for " + feature)
    before, enabled, edited, restored = observations
    for o in observations:
        if (
            not isinstance(o.get("store"), str)
            or not o["store"]
            or o["store"] != before["store"]
            or not isinstance(o.get("baseline_sha256"), str)
            or not re.fullmatch("[a-f0-9]{64}", o["baseline_sha256"])
        ):
            raise ValueError(
                "stateful check requires the same identified store and measured baseline"
            )
    if (
        not isinstance(enabled.get("feature_sha256"), str)
        or not re.fullmatch("[a-f0-9]{64}", enabled["feature_sha256"])
        or restored.get("feature_sha256") != enabled["feature_sha256"]
        or before["baseline_sha256"] != enabled["baseline_sha256"]
        or edited["baseline_sha256"] == enabled["baseline_sha256"]
        or restored["baseline_sha256"] != edited["baseline_sha256"]
    ):
        raise ValueError(
            "stateful round trip did not preserve the optional and baseline edits"
        )


def review_for(db, policy, row, fingerprint):
    attestation = db.execute(
        "SELECT * FROM matrix_review WHERE fingerprint=?", (fingerprint,)
    ).fetchone()
    if (
        attestation
        and attestation["reviewer"] != row["principal"]
        and allowed(policy, "feature-attest", attestation["reviewer"])
    ):
        return json.loads(attestation["evidence"])
    return None


def match(ctrl, project, env, action):
    policy, catalog, flags = ctrl.policy(project, action)
    if policy["environment"] != env:
        raise ValueError("environment outside standing authorization")
    return policy, catalog, flags, model(policy, catalog)


def select(ctrl, project, env, choices=None, *, automatic=False):
    policy, catalog, flags, spec = match(ctrl, project, env, "feature-select")
    with ctrl.db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = latest(db, project, env)
        retry = choices is None
        if retry:
            if not row:
                raise ValueError("review and save a selection first")
            choices = json.loads(row["choices"])
        if (
            not isinstance(choices, dict)
            or (not retry and set(choices) != set(spec["features"]))
            or any(type(v) is not bool for v in choices.values())
        ):
            raise ValueError("choose on or off for every selectable feature")
        conflict(
            catalog,
            {**flags, **{k: v for k, v in choices.items() if k in spec["features"]}},
        )
        if row is None or row["choices"] != encode(choices):
            db.execute(
                "INSERT INTO preference(project,environment,principal,choices,status) VALUES(?,?,?,?,'pending')",
                (project, env, ctrl.principal, encode(choices)),
            )
            row = latest(db, project, env)
        request_id = row["id"]
    fingerprint = ""
    report = None
    try:
        payload, driver = identity(ctrl, policy, catalog, flags, choices)
        fingerprint = payload["fingerprint"]
        # Concurrent redelivery checks the same receipt after the first run finishes.
        with ctrl.lock(project, "matrix-" + fingerprint[:48]), ctrl.db() as db:

            def guard():
                live, _, _, _ = match(ctrl, project, env, "feature-select")
                if live != policy or not allowed(
                    live, "feature-select", row["principal"]
                ):
                    raise ValueError("selection authority or policy changed")
                if latest(db, project, env)["id"] != request_id:
                    raise ValueError("superseded by a later selection")
                ensure_unstopped(db, payload)

            guard()
            db.execute(
                "UPDATE preference SET fingerprint=? WHERE id=?",
                (fingerprint, request_id),
            )
            db.commit()
            persisted = latest(db, project, env)
            saved_choices = json.loads(persisted["choices"])
            payload["saved_request"] = {
                "id": persisted["id"], "environment": env, "choices": saved_choices,
                "needs_review": sorted(set(spec["features"]) - saved_choices.keys()),
            }
            review = review_for(db, policy, row, fingerprint)
            receipt = db.execute(
                "SELECT report FROM matrix_receipt WHERE fingerprint=?", (fingerprint,)
            ).fetchone()
            if receipt and ("review" not in payload["gates"] or review):
                report = json.loads(receipt["report"])
            else:
                if automatic:
                    limit = policy["limits"]["attempts"]
                    used = db.execute(
                        "SELECT COUNT(*) FROM event WHERE project=? AND id=? AND kind='matrix-auto' AND detail=?",
                        (project, request_id, fingerprint),
                    ).fetchone()[0]
                    if used >= limit:
                        raise ValueError(
                            "automatic test attempt limit reached; inspect evidence and explicitly retry"
                        )
                    db.execute(
                        "INSERT INTO event(project,id,kind,detail) VALUES(?,?,?,?)",
                        (project, request_id, "matrix-auto", fingerprint),
                    )
                    db.commit()
                report = run_driver(
                    driver,
                    {**payload, "review": review},
                    guard,
                    policy["limits"].get(
                        "worker_seconds", policy["limits"].get("codex_seconds", 90)
                    ),
                )
            if (
                "review" in payload["gates"]
                and not review
                and all(
                    v == "passed" for k, v in report["gates"].items() if k != "review"
                )
                and all(payload["flags"].get(k) for k in policy["required_gates"])
            ):
                supplied = ctrl.selection_review(
                    {**payload, "result": report}, row["principal"], guard
                )
                if supplied is not None:
                    guard()
                    validate_review(supplied, payload, policy, row["principal"])
                    db.execute(
                        "INSERT OR REPLACE INTO matrix_review(fingerprint,reviewer,evidence) VALUES(?,?,?)",
                        (fingerprint, supplied["reviewer"], encode(supplied)),
                    )
                    db.commit()
                    review = supplied
                    report = run_driver(
                        driver,
                        {**payload, "review": review},
                        guard,
                        policy["limits"].get(
                            "worker_seconds", policy["limits"].get("codex_seconds", 90)
                        ),
                    )
            db.execute("BEGIN IMMEDIATE")
            guard()
            current = identity(ctrl, *ctrl.policy(project, "feature-select"), choices)[
                0
            ]
            if current["fingerprint"] != fingerprint:
                raise ValueError("source or configuration changed during test")
            problems = [k for k, v in report["gates"].items() if v != "passed"]
            problems.extend(
                k for k in policy["required_gates"] if not payload["flags"].get(k)
            )
            if "review" in payload["gates"] and not review_for(
                db, policy, row, fingerprint
            ):
                problems.append("independent review")
            if problems:
                reason = "required gates incomplete: " + ", ".join(
                    sorted(set(problems))
                )
                db.execute(
                    "UPDATE preference SET status='blocked', reason=? WHERE id=?",
                    (reason, request_id),
                )
                db.execute(
                    "INSERT INTO event(project,id,kind,detail) VALUES(?,?,?,?)",
                    (project, request_id, "selection-blocked", encode(report)),
                )
            else:
                db.execute(
                    "INSERT OR IGNORE INTO matrix_receipt(fingerprint,identity,report) VALUES(?,?,?)",
                    (fingerprint, encode(payload), encode(report)),
                )
                if review:
                    report["review"] = review
                    db.execute(
                        "UPDATE matrix_receipt SET report=? WHERE fingerprint=?",
                        (encode(report), fingerprint),
                    )
                previous = active(db, project, env)
                if previous is None or (previous["id"], previous["fingerprint"]) != (
                    request_id,
                    fingerprint,
                ):
                    db.execute(
                        "INSERT OR REPLACE INTO activation VALUES(?,?,?,?)",
                        (project, env, request_id, fingerprint),
                    )
                    db.execute(
                        "INSERT INTO event(project,id,kind,detail) VALUES(?,?,?,?)",
                        (project, request_id, "feature-activated", fingerprint),
                    )
                db.execute(
                    "UPDATE preference SET status='active',reason='' WHERE id=?",
                    (request_id,),
                )
    except (
        OSError,
        ValueError,
        KeyError,
        metadata.PackageNotFoundError,
        subprocess.SubprocessError,
    ) as exc:
        # A duplicate currently being evaluated must not overwrite the runner's result.
        if "job busy" in str(exc):
            raise
        with ctrl.db() as db:
            if report is not None:
                db.execute(
                    "INSERT INTO event(project,id,kind,detail) VALUES(?,?,?,?)",
                    (project, request_id, "selection-blocked", encode(report)),
                )
            db.execute(
                "UPDATE preference SET status='blocked',reason=?,fingerprint=? WHERE id=?",
                (str(exc)[:512], fingerprint, request_id),
            )
    return checklist(ctrl, project)


def validate_review(proof, payload, policy, proposer):
    if (
        not isinstance(proof, dict)
        or proof.get("reviewer") == proposer
        or not allowed(policy, "feature-attest", proof.get("reviewer"))
        or proof.get("verdict") != "approved"
        or not re.fullmatch("[a-f0-9]{64}", proof.get("evidence_sha256", ""))
        or any(
            proof.get(k) != payload[k]
            for k in ("project", "environment", "revision", "fingerprint")
        )
    ):
        raise ValueError(
            "independent review is unauthorized or not bound to this matrix"
        )


def ensure_dispatch(ctrl, project, retry=True):
    policy, catalog, flags = ctrl.policy(project, "start")
    with ctrl.db() as db:
        current = active(db, project, policy["environment"])
        requested = latest(db, project, policy["environment"])
    if not current:
        # Baseline remains usable when a first opt-in is under test.
        return
    state = freshness(
        ctrl,
        policy,
        catalog,
        flags,
        json.loads(current["choices"]),
        current["fingerprint"],
    )
    if state == "current":
        return
    if retry and requested and allowed(policy, "feature-select", ctrl.principal):
        select(ctrl, project, policy["environment"], automatic=True)
        return ensure_dispatch(ctrl, project, retry=False)
    raise ValueError(
        "active feature configuration needs fresh passing evidence before dispatch"
    )


def recover(ctrl, project, env, reason):
    policy, catalog, defaults, spec = match(ctrl, project, env, "feature-select")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 512:
        raise ValueError("record the post-activation failure reason")
    if not spec.get("recovery_compatibility"):
        raise ValueError(
            "no data compatibility contract for automatic feature recovery"
        )
    with ctrl.db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = latest(db, project, env)
        current = active(db, project, env)
        if row and row["status"] == "rolled_back":
            return checklist(ctrl, project)
        if not row or not current or row["id"] != current["id"]:
            raise ValueError("post-activation recovery requires the active request")
        requested = json.loads(row["choices"])
        prior = db.execute(
            "SELECT p.*, e.detail AS verified FROM event e JOIN preference p ON e.id=p.id "
            "WHERE e.project=? AND p.environment=? AND e.kind='feature-activated' AND p.id<? ORDER BY e.rowid DESC",
            (project, env, row["id"]),
        ).fetchall()
        for candidate in prior:
            choices = json.loads(candidate["choices"])
            if set(choices) != set(requested) or any(
                choices[k] and not requested[k] for k in choices
            ):
                continue
            payload, _ = identity(ctrl, policy, catalog, defaults, choices)
            fp = payload["fingerprint"]
            if fp != candidate["verified"]:
                continue
            stored = db.execute(
                "SELECT 1 FROM matrix_receipt WHERE fingerprint=?", (fp,)
            ).fetchone()
            if (
                not stored
                or not allowed(policy, "feature-select", candidate["principal"])
                or (
                    "review" in payload["gates"]
                    and not review_for(db, policy, candidate, fp)
                )
            ):
                continue
            db.execute(
                "UPDATE activation SET id=?,fingerprint=? WHERE project=? AND environment=?",
                (candidate["id"], fp, project, env),
            )
            db.execute(
                "UPDATE preference SET status='rolled_back',reason=? WHERE id=?",
                (reason, row["id"]),
            )
            db.execute(
                "INSERT INTO event(project,id,kind,detail) VALUES(?,?,?,?)",
                (
                    project,
                    row["id"],
                    "feature-recovered",
                    encode(
                        {
                            "fingerprint": fp,
                            "reason": reason,
                            "principal": ctrl.principal,
                        }
                    ),
                ),
            )
            break
        else:
            raise ValueError(
                "no previously verified compatible selection honors the explicit off choices"
            )
    return checklist(ctrl, project)


def attest(ctrl, project, env, fingerprint):
    policy, catalog, flags, _ = match(ctrl, project, env, "feature-attest")
    with ctrl.db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = latest(db, project, env)
        if not row or row["principal"] == ctrl.principal:
            raise ValueError("distinct authorized reviewer required")
        payload, _ = identity(ctrl, policy, catalog, flags, json.loads(row["choices"]))
        if (
            not fingerprint
            or fingerprint != row["fingerprint"]
            or fingerprint != payload["fingerprint"]
        ):
            raise ValueError("review requires the current tested request fingerprint")
        evidence = {
            k: payload[k] for k in ("project", "environment", "fingerprint", "revision")
        }
        evidence.update(reviewer=ctrl.principal, verdict="approved")
        evidence["evidence_sha256"] = digest(evidence)
        db.execute(
            "INSERT OR REPLACE INTO matrix_review(fingerprint,reviewer,evidence) VALUES(?,?,?)",
            (fingerprint, ctrl.principal, encode(evidence)),
        )
        db.execute(
            "INSERT INTO event(project,id,kind,detail) VALUES(?,?,?,?)",
            (project, row["id"], "feature-reviewed", encode(evidence)),
        )
        return evidence
