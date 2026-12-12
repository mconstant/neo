"""Exercise publication with a fixture GitHub transport and a real temporary ZIP payload."""
import hashlib
import io
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch
import zipfile

from behave import then, when

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import candidate


def deliver(context, stop):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("SOURCE", context.sha)
    data = archive.getvalue()
    digest = "sha256:" + hashlib.sha256(data).hexdigest()
    receipt = dict(sha=context.sha, branch=context.branch, repository=context.repo,
                   artifact=2, digest=digest, url="https://example.invalid/run/1")
    tag = "beta-" + context.sha
    context.tags = {}
    context.releases = []
    downloaded = False

    def api(*args, target=None):
        nonlocal downloaded
        path = args[-1]
        if path == "user":
            return {"id": 42, "login": "qa"}
        if path.endswith("/permission"):
            return {"role_name": "maintain"}
        if path.endswith("/zip"):
            target.write(data)
            downloaded = True
            return
        if "--method" in args and "POST" in args:
            assert f"ref=refs/tags/{tag}" in args and f"sha={context.sha}" in args
            context.tags[tag] = context.sha
            return
        if path.endswith(f"/git/ref/tags/{tag}"):
            return {"object": {"sha": context.tags[tag]}}
        if path.endswith(f"/commits/{tag}"):
            return {"sha": context.tags[tag]}
        if path.endswith(f"/releases/tags/{tag}"):
            return context.releases[-1]
        raise AssertionError(args)

    def command(args, **kwargs):
        if args[:3] == ["gh", "release", "create"]:
            assert args[3] == tag and "--prerelease" in args and "--latest=false" in args
            assert "--verify-tag" in args and context.tags.get(tag) == context.sha
            asset = Path(args[4])
            assert asset.read_bytes() == data
            context.releases.append({"prerelease": True, "draft": False,
                                     "assets": [{"name": asset.name, "digest": digest}],
                                     "html_url": "https://example.invalid/release/1"})
            return
        assert args[:2] == ["gh", "api"]
        present = bool(context.releases) if "/releases/" in args[2] else bool(context.tags)
        return SimpleNamespace(returncode=0 if present else 1, stderr="" if present else "HTTP 404")

    def guard():
        if stop and downloaded:
            raise candidate.Blocked("tester delivery stopped")

    with patch.object(candidate, "gh", api), patch.object(candidate.subprocess, "run", command):
        try:
            first = candidate.distribute(receipt, 42, guard)
        except candidate.Blocked as exc:
            assert stop and str(exc) == "tester delivery stopped"
        else:
            assert not stop
            assert candidate.distribute(receipt, 42, guard) == first


@when("the tester publisher delivers the same verified archive twice")
def twice(context):
    deliver(context, False)


@when("publication is stopped after download")
def stopped(context):
    deliver(context, True)


@then("one prerelease has the exact hosted bytes and the stable ref is untouched")
def published(context):
    assert len(context.releases) == 1
    assert context.tags == {"beta-" + context.sha: context.sha}


@then("the publisher creates no tag or release")
def untouched(context):
    assert not context.tags and not context.releases
