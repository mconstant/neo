"""Single-coordinator private issue reporting for one allowlisted synthetic diagnosis."""
import hashlib
import json
import re
import sqlite3
import subprocess
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone

from monkey import run_monkey

LEGACY_REV = "724ae37f86036e233f8abe1ee22162d554c62941"  # pragma: allowlist secret -- historical Git object ID
MARKER = "<!-- neo-quality:synthetic-terminal-job-restarted:v1 -->"


def gh(*args):
    proc = subprocess.run(["gh", *args], check=True, capture_output=True, text=True, timeout=30)
    return proc.stdout.strip()


class PrivateGitHub:
    def __init__(self, policy):
        if policy["action"] != "file-synthetic-finding" or policy["environment"] != "development":
            raise PermissionError("No development filing grant")
        self.repo = policy["repository"]
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", self.repo):
            raise ValueError("Invalid repository")
        self.actor = gh("api", "--hostname", "github.com", "user", "--jq", ".login")
        meta = json.loads(gh("api", "--hostname", "github.com", "repos/" + self.repo))
        if (self.actor != policy["actor"] or meta["full_name"] != self.repo or
                meta["id"] != policy["repository_id"] or meta["visibility"] != "private" or
                not meta["permissions"].get("push") or not meta["has_issues"]):
            raise PermissionError("Private issue route or authenticated principal unavailable")

    def find(self):
        pages = json.loads(gh("api", "--hostname", "github.com", "--paginate", "--slurp",
                              f"repos/{self.repo}/issues?state=all&per_page=100"))
        return next((i["html_url"] for page in pages for i in page if "pull_request" not in i
                     and i["user"]["login"] == self.actor and MARKER in (i["body"] or "")), None)

    def verify_receipt(self, url):
        match = re.fullmatch("https://github[.]com/" + re.escape(self.repo) + "/issues/([0-9]+)", url)
        if not match:
            raise ValueError("Invalid issue receipt")
        issue = json.loads(gh("api", "--hostname", "github.com", f"repos/{self.repo}/issues/{match[1]}"))
        if issue["user"]["login"] != self.actor or MARKER not in (issue["body"] or ""):
            raise ValueError("Issue receipt no longer matches finding")
        return issue["html_url"]

    def create(self, body):
        with tempfile.NamedTemporaryFile(mode="w") as handle:
            handle.write(body)
            handle.flush()
            return gh("issue", "create", "--repo", "github.com/" + self.repo, "--title",
                      "[Synthetic demonstration] Duplicate start restarts a stopped fixture job",
                      "--body-file", handle.name)


@contextmanager
def locked(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        db.rollback()
        raise
    else:
        db.commit()


def file_demo(route, database, seed):
    """Commit a durable reservation before POST. Unknown outcomes require reconciliation."""
    finding = run_monkey(seed, demo=True)
    if (finding["status"] != "finding" or finding["minimized"] != ["start", "stop", "start"]
            or finding["fixture"] != "legacy"):
        raise ValueError("Synthetic signature was not reproduced")
    key = hashlib.sha256((route.repo + MARKER).encode()).hexdigest()
    day = datetime.now(timezone.utc).date().isoformat()
    db = sqlite3.connect(database, isolation_level=None, timeout=35)
    try:
        db.execute("CREATE TABLE IF NOT EXISTS reports(key TEXT PRIMARY KEY, day TEXT, url TEXT)")
        with locked(db):
            prior = db.execute("SELECT url FROM reports WHERE key=?", (key,)).fetchone()
            if prior and prior[0]:
                return {"status": "deduplicated", "url": route.verify_receipt(prior[0])}
            existing = route.find()
            if existing:
                db.execute("INSERT OR REPLACE INTO reports VALUES(?,?,?)", (key, day, existing))
                return {"status": "deduplicated", "url": existing}
            if prior:
                raise RuntimeError("Prior reservation has no visible issue; reconcile before retrying")
            if db.execute("SELECT COUNT(*) FROM reports WHERE day=?", (day,)).fetchone()[0] >= 1:
                raise RuntimeError("Daily issue limit reached")
            db.execute("INSERT INTO reports VALUES(?,?,NULL)", (key, day))
        # Issue body contains only catalogued synthetic data and a verified integer seed.
        body = f"""Controlled synthetic failure in the Neo quality fixture. Severity low. Owner: development framework maintainer.

Reproduce with Python 3.12 and `python quality.py monkey --demo --seed {int(seed)}` in adapters/quality.
The minimized events are start, stop, start. The expected terminal state is stopped. The legacy fixture returns running.
Affected synthetic revision: `{LEGACY_REV}`. The regression scenario is `features/quality.feature`, “A stopped job stays stopped after a duplicate delivery”.
Correction and operational notes: `adapters/quality/README.md`, “Terminal state regression”. Release pending review.

{MARKER}
"""
        url = route.create(body)
        with locked(db):
            db.execute("UPDATE reports SET url=? WHERE key=?", (url, key))
        return {"status": "created", "url": url}
    finally:
        db.close()
