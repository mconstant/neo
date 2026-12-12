"""One tool-free planning/review turn through Hermes Agent's native provider transport."""

import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

# Public NousResearch/hermes-agent Git revision, also linked in hermes_tests/README.md.
REVISION = "56b897886c4709c56b915c6e8b3bf90654052fca"  # pragma: allowlist secret
MODEL = re.compile(r"glm-[a-z0-9]+(?:[.-][a-z0-9]+)*\Z")
LIVE_ENDPOINTS = {"https://api.z.ai/api/paas/v4", "https://api.z.ai/api/coding/paas/v4"}
LIMIT = 262144


class Blocked(ValueError):
    """The attempt cannot produce a valid receipt."""


def require(condition, reason):
    if not condition:
        raise Blocked(reason)


def select(provider, model):
    require(provider in ("zai", "loopback") and isinstance(model, str) and len(model) <= 80
            and MODEL.fullmatch(model), "Hermes requires an explicit approved GLM model and provider")


def command(profile, cwd):
    require(profile.get("host") == "hermes", "invalid Hermes host")
    provider, model = profile.get("provider"), profile.get("model")
    select(provider, model)
    return [sys.executable, "-I", "-S", "-B", str(Path(__file__).resolve()), provider, model]


def result(stream):
    data = stream.read(LIMIT + 1) if hasattr(stream, "read") else stream
    require(isinstance(data, (bytes, str)) and len(data) <= LIMIT, "invalid Hermes receipt length")
    record = json.loads(data)
    require(type(record) is dict and set(record) == {"thread", "output", "reported_model"}
            and record["thread"] is None and type(record["output"]) is str and record["output"].strip()
            and type(record["reported_model"]) is str and MODEL.fullmatch(record["reported_model"]),
            "incomplete Hermes receipt")
    return record


def private_file(name, limit):
    path = Path(name)
    require(path.is_absolute(), "Hermes provisioning files require absolute paths")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077,
                "Hermes provisioning file must be owner-only")
        raw = stream.read(limit + 1)
        require(0 < len(raw) <= limit, "invalid Hermes provisioning file length")
        return raw


def load_route(provider, model):
    cfg = json.loads(private_file(os.environ["NEO_HERMES_CONFIG"], 16384))
    require(set(cfg) == {"version", "python", "source", "providers"} and cfg["version"] == 1,
            "invalid Hermes installation configuration")
    interpreter, src = Path(cfg["python"]), Path(cfg["source"])
    require(interpreter.is_absolute() and interpreter.is_file() and src.is_absolute() and src.is_dir(),
            "Hermes needs an installed interpreter and pinned source checkout")
    # Do not follow source selection through caller-provided Git config or environment.
    git = ["git", "--no-replace-objects", "-C", str(src)]
    clean_env = {"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    for args, expected in ((["rev-parse", "--verify", "HEAD"], REVISION.encode()),
                           (["status", "--porcelain", "--untracked-files=normal"], b"")):
        check = subprocess.run(git + args, env=clean_env, capture_output=True, timeout=15)
        require(check.returncode == 0 and check.stdout.strip() == expected, "Hermes checkout differs from pinned runtime")
    route = cfg["providers"].get(provider)
    fields = {"base_url", "models", "credential_file"} if provider == "zai" else {"base_url", "models"}
    require(type(route) is dict and set(route) == fields and type(route["models"]) is list and model in route["models"],
            "no enrolled Hermes route for this model")
    endpoint = route["base_url"]
    if provider == "zai":
        require(endpoint in LIVE_ENDPOINTS, "unapproved Z.AI endpoint")
        credential = private_file(route["credential_file"], 4096).decode().strip()
        require(credential and credential.isascii() and all(32 < ord(c) < 127 for c in credential),
                "invalid provisioned Z.AI credential")
    else:
        match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/v1", endpoint)
        require(match and int(match[1]) <= 65535, "fixture route must be IPv4 loopback")
        credential = "neo-synthetic-fixture"
    return interpreter, src, endpoint, credential


def launch(provider, model):
    select(provider, model)
    interpreter, src, endpoint, credential = load_route(provider, model)
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as home:
        # Fresh process and profile. No ambient keys, proxies, PYTHONPATH, Git settings or workspace.
        env = {"HOME": home, "PATH": os.defpath, "HERMES_HOME": home + "/profile",
               "HERMES_RUNTIME_DIR": home + "/runtime", "TMPDIR": home, "NEO_TURN_KEY": credential}
        args = [str(interpreter), "-I", "-B", str(Path(__file__).resolve()), "--turn", str(src), provider, model, endpoint]
        return subprocess.run(args, cwd=home, env=env, timeout=65).returncode


def turn(src, provider, model, endpoint):
    sys.path.insert(0, src)
    import httpx
    from openai.types.chat import ChatCompletion
    from agent.transports.chat_completions import ChatCompletionsTransport

    key = os.environ.pop("NEO_TURN_KEY")
    raw = sys.stdin.buffer.read(LIMIT + 1)
    require(0 < len(raw) <= LIMIT, "invalid task size")
    request = json.loads(raw)
    require(type(request) is dict and set(request) == {"contract", "task", "base", "revision", "patch"}
            and all(type(v) is str for v in request.values()) and request["contract"] and request["task"],
            "invalid coordinator task")
    messages = [{"role": "system", "content": request["contract"]},
                {"role": "user", "content": json.dumps({k: v for k, v in request.items() if k != "contract"})}]
    transport = ChatCompletionsTransport()
    body = transport.build_kwargs(model, messages, tools=None, provider_name="zai", base_url=endpoint, max_tokens=2048)
    require(set(body) <= {"model", "messages", "max_tokens", "max_completion_tokens"} and body["model"] == model
            and body["messages"] == messages, "Hermes transport exceeded the authorized text-only request")
    # This adapter owns the single send. No ambient transport, proxy, redirect, tool dispatcher or fallback.
    with httpx.Client(trust_env=False, follow_redirects=False, timeout=30.0) as client:
        with client.stream("POST", endpoint + "/chat/completions", json=body,
                           headers={"Authorization": "Bearer " + key, "Accept-Encoding": "identity"}) as response:
            require(response.status_code == 200, f"provider HTTP status {response.status_code}")
            require(response.headers.get("Content-Encoding", "identity") == "identity",
                    "provider returned an unsupported encoding")
            data = bytearray()
            for chunk in response.iter_raw(chunk_size=8192):
                data.extend(chunk)
                require(len(data) <= LIMIT, "provider response too large")
    completion = ChatCompletion.model_validate_json(bytes(data))
    require(completion.model == model and len(completion.choices) == 1 and transport.validate_response(completion),
            "provider returned an invalid or substituted model")
    choice = completion.choices[0]
    require(choice.finish_reason == "stop" and choice.message.role == "assistant"
            and not choice.message.tool_calls and not choice.message.function_call and not choice.message.refusal,
            "tool request, partial or refused Hermes turn")
    answer = transport.normalize_response(completion)
    require(answer.finish_reason == "stop" and not answer.tool_calls and isinstance(answer.content, str)
            and answer.content.strip(), "Hermes returned no complete text")
    print(json.dumps({"thread": None, "output": answer.content, "reported_model": completion.model}))
    return 0


if __name__ == "__main__":
    try:
        if len(sys.argv) == 3:
            sys.exit(launch(*sys.argv[1:]))
        require(len(sys.argv) == 6 and sys.argv[1] == "--turn", "invalid launcher invocation")
        sys.exit(turn(*sys.argv[2:]))
    except Blocked as error:
        print(f"Hermes blocked: {error}", file=sys.stderr)
        sys.exit(2)
    except Exception:
        # SDK validation errors can contain response or task text. Keep diagnostics private.
        print("Hermes runtime, configuration or provider unavailable", file=sys.stderr)
        sys.exit(2)
