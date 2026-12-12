"""Verify GitHub-hosted tester artifacts against an exact repository, branch and commit."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote


class Blocked(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise Blocked(reason)


def gh(*args, target=None):
    result = subprocess.run(["gh", *args], stdout=target or subprocess.PIPE, check=True)
    if target is None and result.stdout:
        return json.loads(result.stdout)


def check_source(branch, sha):
    require(re.fullmatch(r"(beta|release)/[A-Za-z0-9][A-Za-z0-9._/-]*", branch), "expected beta/ or release/ branch")
    require(re.fullmatch(r"[0-9a-f]{40}", sha), "expected full lowercase commit SHA")


def evidence(repo, branch, sha, required, run, jobs, artifacts, base_status=None):
    check_source(branch, sha)
    require(base_status in (None, "ahead", "identical"), "candidate must include the current main commit")
    require(run["repository"]["full_name"] == run["head_repository"]["full_name"] == repo, "repository mismatch")
    require(run["head_sha"] == sha and run["head_branch"] == branch, "source mismatch")
    require(run["path"] == ".github/workflows/candidate.yml" and run["event"] == "push", "incorrect workflow or event")
    require(run["status"] == "completed" and run["conclusion"] == "success", "candidate pipeline did not pass")
    for name in [*required, "package"]:
        matches = [j for j in jobs if j["name"] == name]
        require(len(matches) == 1 and matches[0]["status"] == "completed" and matches[0]["conclusion"] == "success", f"required job unavailable or unsuccessful: {name}")
    expected = f"beta-{sha}-{run['run_attempt']}"
    matches = [a for a in artifacts if a["name"] == expected and not a["expired"]]
    require(len(matches) == 1, "candidate archive missing, expired or ambiguous; run a fresh candidate")
    a = matches[0]
    require(re.fullmatch(r"sha256:[a-f0-9]{64}", a.get("digest") or ""), "missing immutable archive digest")
    return {"repository": repo, "branch": branch, "sha": sha, "run": run["id"], "attempt": run["run_attempt"],
            "artifact": a["id"], "digest": a["digest"], "url": run["html_url"]}


def inspect(repo, branch, sha, required, base, wait):
    check_source(branch, sha)
    require(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo), "invalid repository")
    def api(path):
        return gh("api", f"repos/{repo}/{path}")
    require(api("branches/"+quote(branch, safe=""))["commit"]["sha"] == sha, "branch moved")
    stop = time.monotonic() + wait
    while True:
        page = api(f"actions/runs?head_sha={sha}&event=push&branch={quote(branch,safe='')}&per_page=100")
        require(page["total_count"] <= 100, "candidate run search truncated")
        matches = [r for r in page["workflow_runs"] if r["path"] == ".github/workflows/candidate.yml"]
        require(len(matches) <= 1, "ambiguous candidate pipeline")
        if matches and matches[0]["status"] == "completed":
            break
        require(time.monotonic() < stop, "candidate pipeline pending or missing")
        time.sleep(10)
    run = matches[0]
    jobs = api(f"actions/runs/{run['id']}/jobs?per_page=100")
    artifacts = api(f"actions/runs/{run['id']}/artifacts?per_page=100")
    require(jobs["total_count"] <= 100 and artifacts["total_count"] <= 100, "evidence listing truncated")
    status = None
    if base:
        require(re.fullmatch(r"[a-f0-9]{40}", base), "invalid stable base")
        require(api("branches/main")["commit"]["sha"] == base, "stable base moved")
        status = api(f"compare/{base}...{sha}")["status"]
    latest = api(f"actions/runs/{run['id']}")
    require(latest["run_attempt"] == run["run_attempt"], "workflow restarted")
    require(api("branches/"+quote(branch, safe=""))["commit"]["sha"] == sha, "branch moved during verification")
    return evidence(repo, branch, sha, required, latest, jobs["jobs"], artifacts["artifacts"], status)


def distribute(receipt, actor_id, guard):
    repo, sha = receipt["repository"], receipt["sha"]
    require(receipt["branch"].startswith("beta/"), "publication requires a beta branch")
    actor = gh("api", "user")
    require(type(actor_id) is int and actor["id"] == actor_id, "actor outside tester publication scope")
    access = gh("api", f"repos/{repo}/collaborators/{actor['login']}/permission")
    require(access["role_name"] in ("maintain", "admin"), "maintainer access required")
    check_source(receipt["branch"], sha)
    guard()
    tag = "beta-" + sha
    name = tag + ".zip"
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch)/name
        with path.open("wb") as out:
            gh("api", f"repos/{repo}/actions/artifacts/{receipt['artifact']}/zip", target=out)
        with path.open("rb") as data:
            digest = "sha256:" + hashlib.file_digest(data, "sha256").hexdigest()
        require(digest == receipt["digest"], "downloaded archive differs from CI")
        # Only an actual 404 means absent. In particular a failed read may not trigger a second write.
        ref = f"repos/{repo}/releases/tags/{tag}"
        existing = subprocess.run(["gh","api",ref],capture_output=True,text=True)
        if existing.returncode:
            require("HTTP 404" in existing.stderr, "release lookup failed")
            tag_ref = f"repos/{repo}/git/ref/tags/{tag}"
            lookup = subprocess.run(["gh","api",tag_ref],capture_output=True,text=True)
            if lookup.returncode:
                require("HTTP 404" in lookup.stderr, "tag lookup failed")
                guard()
                gh("api","--method","POST",f"repos/{repo}/git/refs","-f",f"ref=refs/tags/{tag}","-f",f"sha={sha}")
            require(gh("api", tag_ref)["object"]["sha"] == sha, "conflicting immutable beta tag")
            guard()
            subprocess.run(["gh","release","create",tag,str(path),"--repo",repo,"--verify-tag",
                            "--prerelease","--latest=false","--title",tag,"--notes",
                            f"Tester build from {sha}.\n\n{receipt['url']}\n\nArchive {digest}"],check=True)
        published = gh("api", ref)
        require(published["prerelease"] and not published["draft"], "tag does not identify a published prerelease")
        require(gh("api",f"repos/{repo}/commits/{tag}")["sha"] == sha, "tag points to other source")
        require([(a["name"],a.get("digest")) for a in published["assets"]] == [(name,digest)], "published assets differ; inspect existing release")
        return {**receipt,"beta_url":published["html_url"]}


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository")
    parser.add_argument("branch")
    parser.add_argument("sha")
    parser.add_argument("--require",action="append",required=True)
    parser.add_argument("--base")
    parser.add_argument("--wait",type=int,choices=range(0,3601),metavar="SECONDS",default=0)
    args=parser.parse_args()
    try:
        print(json.dumps(inspect(args.repository,args.branch,args.sha,args.require,args.base,args.wait),indent=2))
    except (Blocked,KeyError,subprocess.CalledProcessError) as err:
        sys.exit(f"Blocked: {err}")
