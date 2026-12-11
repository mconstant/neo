"""A closed, synthetic status machine used only by the quality test adapter."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

EVENTS = ("start", "stop", "finish", "", None, 7)


def transition(state, event):
    if state == "queued" and event == "start":
        return "running"
    if state == "running" and event in ("stop", "finish"):
        return {"stop": "stopped", "finish": "verified"}[event]
    return state


PAGE = b"""<!doctype html><meta charset="utf-8"><title>Synthetic job</title>
<h1>Job evidence</h1><details><summary>Inspect job</summary>
<p data-testid="status">Job 17 is verified</p></details>"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/job/17":
            self.send_error(404)
            return
        self.send_response(200)
        for name, value in {
            "Content-Type": "text/html; charset=utf-8",
            "Content-Length": str(len(PAGE)),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
        }.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, *args):
        pass


@contextmanager
def synthetic_server():
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/job/17"
        finally:
            server.shutdown()
            thread.join(2)
