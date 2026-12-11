"""Opt-in synthetic browser journey and passive loopback HTTP checks."""
import hashlib
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

from fixture import synthetic_server


def passive():
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
               "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'"}
    with synthetic_server() as url:
        # No target argument, external redirects or proxies. Fixture implements only one GET.
        with build_opener(ProxyHandler({})).open(url, timeout=2) as response:
            actual = {name: response.headers.get(name) for name in headers}
            matches = response.status == 200 and actual == headers
    return {"status": "passed" if matches else "finding", "headers": actual,
            "severity": None if matches else "low", "target": "loopback-synthetic-job"}


def artifact_store(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise ValueError("Use an owner-only evidence directory (0700)")
    for path in root.glob("journey-*"):
        if (re.fullmatch(r"journey-[a-z0-9_]{8}", path.name) and path.is_dir()
                and not path.is_symlink() and (path / ".neo-quality").is_file()
                and time.time() - path.stat().st_mtime > 3 * 86400):
            shutil.rmtree(path)
    return root


def browser_journey(root, suite=False, video=True, stop=None, runner_available=True):
    if stop and stop.exists():
        return {"status": "stopped", "video": "not_applicable"}
    if not suite:
        return {"status": "disabled", "video": "not_applicable"}
    if not runner_available:
        return {"status": "blocked", "video": "unavailable"}
    from playwright.sync_api import expect, sync_playwright
    import av

    run = Path(tempfile.mkdtemp(prefix="journey-", dir=artifact_store(root)))
    (run / ".neo-quality").touch()
    with synthetic_server() as url, sync_playwright() as pw:
        browser = pw.chromium.launch(timeout=5000)
        context = browser.new_context(record_video_dir=run if video else None,
                                      service_workers="block", viewport={"width": 640, "height": 480})
        context.route("**/*", lambda route: route.continue_() if route.request.url == url else route.abort())
        context.set_default_timeout(3000)
        context.tracing.start(screenshots=True, snapshots=True)
        try:
            page = context.new_page()
            page.goto(url)
            page.get_by_text("Inspect job", exact=True).click()
            expect(page.get_by_test_id("status")).to_have_text("Job 17 is verified")
            page.screenshot(path=run / "status.png")
            version = browser.version
            path = page.video.path() if video else None
        finally:
            context.tracing.stop(path=run / "trace.zip")
            context.close()
            browser.close()
    report = {"status": "passed", "video": "disabled", "browser": version, "artifacts": str(run)}
    if video:
        with av.open(str(path)) as movie:
            frames = sum(1 for frame in movie.decode(video=0) if frame.width and frame.height)
        if frames == 0:
            raise ValueError("Video contains no decodable frames")
        report.update(video="verified", frames=frames, video_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    return report
