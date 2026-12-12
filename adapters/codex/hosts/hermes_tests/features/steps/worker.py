from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading

from behave import given, when, then
import hermes


@given("an isolated workspace and a loopback Chat Completions fixture")
def fixture(c):
    c.tmp = tempfile.TemporaryDirectory()
    c.add_cleanup(c.tmp.cleanup)
    c.root = Path(c.tmp.name)
    c.cwd = c.root / "sandbox"
    c.cwd.mkdir()
    (c.cwd / "AGENTS.md").write_text("workspace-marker-should-never-be-sent")
    c.calls = []
    c.header = []
    c.behavior = "success"

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            c.calls.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            c.header.append(self.headers["Authorization"])
            if c.behavior == "reject":
                self.send_error(404, "synthetic missing model")
                return
            model = "glm-4.7" if c.behavior == "substitute" else c.calls[-1][1]["model"]
            msg = {"role": "assistant", "content": "Fixture plan output"}
            if c.behavior == "tools":
                msg["tool_calls"] = [{"id": "test", "type": "function",
                                      "function": {"name": "fixture", "arguments": "{}"}}]
            response = json.dumps({"id": "fixture-turn", "object":"chat.completion", "created":1, "model":model,
                                   "choices":[{"index":0,"finish_reason":"stop","message":msg}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type","application/json")
            self.send_header("Content-Length",str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    c.add_cleanup(server.server_close)
    c.add_cleanup(server.shutdown)
    c.profile = {"host": "hermes", "model": "glm-5.3", "provider": "loopback"}
    path = c.root / "fixture-policy.json"
    path.write_text(json.dumps({"version":1, "python":os.environ["TEST_HERMES_PYTHON"],
                                "source":os.environ["TEST_HERMES_SOURCE"],
                                "providers":{"loopback":{"base_url": f"http://127.0.0.1:{server.server_port}/v1",
                                                         "models":["glm-5.3"]}}}))
    path.chmod(0o600)
    c.env = {**os.environ, "NEO_HERMES_CONFIG":str(path), "ZAI_API_KEY":"ambient-marker-not-for-fixture"}
    c.request = {"contract":"Summarize these supplied changes only", "task":"synthetic arithmetic fixture",
                 "base":"a"*40, "revision":"b"*40, "patch":""}


def run(c):
    argv = hermes.command(c.profile, c.cwd)
    c.outcome = subprocess.run(argv, cwd=c.cwd, env=c.env, input=json.dumps(c.request).encode(),
                               capture_output=True, timeout=80)


@when("the worker plans a synthetic task with the pinned Hermes runtime")
def planned(c):
    run(c)
    assert c.outcome.returncode == 0, c.outcome.stderr.decode()


@then("the server sees only the supplied task context and no tools")
def check_input(c):
    (path, body), = c.calls
    assert path == "/v1/chat/completions" and body["model"] == c.profile["model"] and "tools" not in body
    system, user = body["messages"]
    assert system == {"role":"system","content":c.request["contract"]}
    assert user["role"] == "user" and json.loads(user["content"]) == {k:v for k,v in c.request.items() if k != "contract"}
    assert "workspace-marker" not in json.dumps(body)


@then("the result contains the fixture output and provider-reported model")
def output(c):
    assert hermes.result(BytesIO(c.outcome.stdout)) == {"thread":None, "output":"Fixture plan output", "reported_model":"glm-5.3"}


@then("the loopback request carries only the fixture credential")
def keys(c):
    assert c.header == ["Bearer neo-synthetic-fixture"]


@when("the model endpoint rejects the configured model")
def rejected(c):
    c.behavior = "reject"
    run(c)


@when("the endpoint replies under another model identity")
def substituted(c):
    c.behavior = "substitute"
    run(c)


@when("the endpoint returns an unsolicited tool request")
def tooling(c):
    c.behavior = "tools"
    run(c)


@then("no fallback provider or model is tried and the job fails")
@then("the job fails without returning a successful receipt")
@then("the job fails without a tool side effect")
def fail(c):
    assert c.outcome.returncode != 0 and c.outcome.stdout == b""
    assert len(c.calls) == 1 and c.calls[0][1]["model"] == c.profile["model"]
    assert {p.name for p in c.cwd.iterdir()} == {"AGENTS.md"}


@given("the provisioned route has {condition}")
def unsafe_config(c, condition):
    path = Path(c.env["NEO_HERMES_CONFIG"])
    cfg = json.loads(path.read_text())
    if condition == "group-readable config":
        path.chmod(0o640)
    elif condition == "unenrolled model":
        c.profile["model"] = "glm-never-enrolled"
    elif condition in ("live route to loopback", "group-readable live key"):
        c.profile["provider"] = "zai"
        key_file = c.root / "synthetic-credential"
        key_file.write_text("credential-for-fixture-only")
        key_file.chmod(0o640 if condition == "group-readable live key" else 0o600)
        cfg["providers"]["zai"] = {**cfg["providers"]["loopback"], "credential_file":str(key_file)}
        if condition == "group-readable live key":
            cfg["providers"]["zai"]["base_url"] = "https://api.z.ai/api/paas/v4"
        path.write_text(json.dumps(cfg))
    else:
        raise ValueError(condition)


@when("the synthetic worker starts")
def start(c):
    run(c)


@then("it stops before contacting the endpoint")
def check_block(c):
    assert c.outcome.returncode != 0 and not c.outcome.stdout and c.calls == []
