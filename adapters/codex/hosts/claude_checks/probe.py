"""Run the pinned native client against a synthetic loopback Messages stream."""

import io
import json
import os
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import claude


class Messages(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if not self.path.startswith("/v1/messages") or request.get("tools"):
            self.send_error(400)
            return
        if self.path.startswith("/v1/messages/count_tokens"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"input_tokens":2}')
            return
        self.server.turns += 1
        message = {
            "id": "msg_synthetic",
            "type": "message",
            "role": "assistant",
            "model": request["model"],
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": 2, "output_tokens": 0},
        }
        events = [
            {"type": "message_start", "message": message},
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "Fixture verified."},
            },
            {"type": "content_block_stop", "index": 0},
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                "usage": {"output_tokens": 3},
            },
            {"type": "message_stop"},
        ]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for event in events:
            self.wfile.write(
                f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode()
            )


def main():
    binary = str(Path(sys.argv[1]).resolve(strict=True))
    profile = {"host": "claude", "provider": "anthropic", "model": "opus"}
    prompt = b"Reply using exactly the words Fixture verified."
    with tempfile.TemporaryDirectory() as scratch:
        no_key = subprocess.run(
            claude.command(profile, scratch),
            check=False,
            cwd=scratch,
            input=prompt,
            capture_output=True,
            env={"PATH": os.defpath, "NEO_CLAUDE_BIN": binary},
            timeout=15,
        )
        events = list(map(json.loads, no_key.stdout.splitlines()))
        if no_key.returncode != 1 or events[-1].get("api_error") != "no_credential":
            sys.exit("Unexpected unauthenticated native outcome")
    with (
        tempfile.TemporaryDirectory() as scratch,
        ThreadingHTTPServer(("127.0.0.1", 0), Messages) as server,
    ):
        server.turns = 0
        threading.Thread(target=server.serve_forever, daemon=True).start()
        # The fixture alone supplies a loopback URL and a dummy key. The production
        # launcher excludes endpoint overrides and all alternate-provider credentials.
        env = claude.environment(scratch)
        env.update(
            ANTHROPIC_API_KEY=str(uuid4()),
            ANTHROPIC_BASE_URL=f"http://127.0.0.1:{server.server_port}",
        )
        try:
            native = subprocess.run(
                [binary, *claude.arguments("opus")],
                env=env,
                cwd=scratch,
                input=prompt,
                capture_output=True,
                timeout=15,
                check=True,
            )
            receipt = claude.result(
                io.BytesIO(
                    b'{"type":"neo.claude_role","model":"opus"}\n' + native.stdout
                )
            )
            if server.turns != 1 or receipt["output"] != "Fixture verified.":
                sys.exit("Unexpected loopback result")
            print(
                json.dumps(
                    {
                        "native_version": claude.VERSION,
                        "missing_auth": "blocked",
                        "loopback_fixture": "passed",
                        "reported_model": receipt["reported_model"],
                        "live_anthropic": "pending",
                    }
                )
            )
        finally:
            server.shutdown()


if __name__ == "__main__":
    main()
