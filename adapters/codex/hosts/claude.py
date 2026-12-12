"""No-tool, single-turn Claude Code transport for a trusted disposable POSIX worker."""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

VERSION = "2.1.341"
MODEL = re.compile(r"(?:opus|claude-opus-[0-9]+(?:-[a-z0-9]+)*)")
BUILTINS = ("agents-md", "privacy", "plugin-authoring", "verbs")
EMPTY_LISTS = (
    "tools",
    "mcp_servers",
    "plugins",
    "skills",
    "slash_commands",
    "agents",
    "additional_directories",
)


def require(value, message):
    if not value:
        raise ValueError(message)


def empty_directory(path):
    p = Path(path)
    require(
        p.is_absolute()
        and p.is_dir()
        and p == p.resolve()
        and p.stat().st_uid == os.getuid()
        and not (p.stat().st_mode & 0o077)
        and not any(p.iterdir()),
        "Claude requires an empty private scratch directory",
    )
    return p


def command(profile, cwd):
    require(
        profile.get("host") == "claude" and profile.get("provider") == "anthropic",
        "Claude profile requires direct Anthropic provider",
    )
    model = profile.get("model")
    require(
        isinstance(model, str) and MODEL.fullmatch(model), "invalid Claude Opus model"
    )
    return [
        sys.executable,
        "-I",
        str(Path(__file__).resolve()),
        "launch",
        model,
        str(empty_directory(cwd)),
    ]


def arguments(model):
    settings = {
        "switchModelsOnFlag": False,
        "fallbackModel": [],
        "disableAllHooks": True,
        "enabledPlugins": {f"cc-plugin-{name}@builtin": False for name in BUILTINS},
        "availableModels": [model],
    }
    return [
        "--bare",
        "--restricted",
        "--print",
        "--verbose",
        "--output-format",
        "stream-json",
        "--model",
        model,
        "--tools",
        "",
        "--disallowedTools",
        "*",
        "--strict-mcp-config",
        "--mcp-config",
        '{"mcpServers":{}}',
        "--setting-sources",
        "",
        "--settings",
        json.dumps(settings),
        "--permission-mode",
        "dontAsk",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--max-turns",
        "1",
    ]


def environment(cwd):
    env = {
        "PATH": os.defpath,
        "HOME": str(cwd),
        "TMPDIR": str(cwd),
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "CLAUDE_AGENT_SDK_DISABLE_BUILTIN_AGENTS": "1",
    }
    key = os.environ.get("ANTHROPIC_API_KEY")
    if key:
        env["ANTHROPIC_API_KEY"] = key
    return env


def launch(model, cwd):
    require(
        MODEL.fullmatch(model) and Path.cwd() == empty_directory(cwd),
        "invalid Claude launch context",
    )
    binary = os.environ.get("NEO_CLAUDE_BIN") or shutil.which("claude")
    require(binary and Path(binary).is_absolute(), "Claude Code executable unavailable")
    binary = Path(binary).resolve(strict=True)
    require(
        not binary.is_relative_to(Path.cwd()), "Claude executable inside job scratch"
    )
    env = environment(cwd)
    version = subprocess.run(
        [binary, "--version"],
        env={k: v for k, v in env.items() if k != "ANTHROPIC_API_KEY"},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
        text=True,
        timeout=5,
    )
    require(
        version.stdout.strip() == VERSION + " (Claude Code)",
        "unsupported Claude Code version",
    )
    print(json.dumps({"type": "neo.claude_role", "model": model}), flush=True)
    os.execve(binary, [str(binary), *arguments(model)], env)


def result(stream):
    events = []
    size = 0
    for line in stream:
        size += len(line)
        require(
            size <= 2**20 and len(events) < 128, "Claude role output exceeded bounds"
        )
        event = json.loads(line)
        require(type(event) is dict, "invalid Claude event")
        if event.get("type") == "system" and event.get("subtype") == "ui_invalidate":
            continue
        events.append(event)
    require(len(events) == 4, "incomplete or additional Claude events")
    selected, init, answer, done = events
    requested = selected.get("model")
    require(
        selected.get("type") == "neo.claude_role"
        and isinstance(requested, str)
        and MODEL.fullmatch(requested),
        "missing configured Claude model",
    )
    actual = init.get("model")
    require(
        init.get("type") == "system"
        and init.get("subtype") == "init"
        and init.get("claude_code_version") == VERSION
        and init.get("permissionMode") == "dontAsk"
        and all(init.get(k) == [] for k in EMPTY_LISTS),
        "unexpected Claude tools or initialization",
    )
    require(
        isinstance(actual, str)
        and actual.startswith("claude-opus-")
        and MODEL.fullmatch(actual)
        and (requested == "opus" or actual == requested),
        "Claude model mismatch",
    )
    session = init.get("session_id")
    require(
        isinstance(session, str)
        and session
        and all(e.get("session_id") == session for e in (answer, done)),
        "Claude session mismatch",
    )
    msg = answer.get("message") or {}
    require(
        type(msg) is dict
        and answer.get("type") == "assistant"
        and not answer.get("error")
        and not answer.get("is_api_error_message")
        and not answer.get("parent_tool_use_id")
        and msg.get("role") == "assistant"
        and msg.get("model") == actual
        and msg.get("stop_reason") in (None, "end_turn"),
        "Claude refusal, redirected model or invalid answer",
    )
    parts = msg.get("content")
    require(isinstance(parts, list) and parts, "missing Claude content")
    text = []
    for part in parts:
        require(
            type(part) is dict
            and part.get("type") in ("text", "thinking", "redacted_thinking"),
            "non-text Claude tool or refusal event",
        )
        if part["type"] == "text":
            require(isinstance(part.get("text"), str), "invalid Claude text block")
            text.append(part["text"])
    output = done.get("result")
    usage = done.get("modelUsage")
    require(
        done.get("type") == "result"
        and done.get("subtype") == "success"
        and done.get("is_error") is False
        and done.get("terminal_reason") == "completed"
        and done.get("stop_reason") == "end_turn"
        and done.get("num_turns") == 1
        and done.get("permission_denials") == []
        and done.get("safety_stops") == 0
        and not done.get("api_error")
        and isinstance(usage, dict)
        and set(usage) == {actual}
        and isinstance(usage[actual], dict)
        and usage[actual].get("provider") == "firstParty"
        and isinstance(output, str)
        and output.strip()
        and output.strip() == "".join(text).strip(),
        "Claude turn did not produce one complete direct-provider answer",
    )
    return {"thread": session, "output": output, "reported_model": actual}


if __name__ == "__main__":
    try:
        require(
            len(sys.argv) == 4 and sys.argv[1] == "launch",
            "invalid Claude launcher invocation",
        )
        launch(sys.argv[2], sys.argv[3])
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(2)
