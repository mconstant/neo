import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

import claude
from behave import given, then, when


@given("a trusted Claude Opus profile")
def trusted(c):
    temp = tempfile.TemporaryDirectory()
    c.add_cleanup(temp.cleanup)
    c.root = Path(temp.name)
    c.cwd = c.root / "scratch"
    c.cwd.mkdir(mode=0o700)
    c.profile = {"host": "claude", "model": "opus", "provider": "anthropic"}


@when("its isolated CLI process is launched with synthetic credentials")
def launch(c):
    fixture_value = str(uuid4())
    fake = c.root / "claude"
    fake.write_text(
        "#!"
        + sys.executable
        + """
import json,os,sys
if sys.argv[1:]==["--version"]:
    print("2.1.341 (Claude Code)")
else:
    print(json.dumps({"argv":sys.argv[1:],"env_keys":sorted(os.environ),
                      "fixture_key":os.environ.get("ANTHROPIC_API_KEY")==FIXTURE_VALUE,"stdin":sys.stdin.read()}))
""".replace("FIXTURE_VALUE", repr(fixture_value))
    )
    fake.chmod(0o700)
    env = {
        **os.environ,
        "NEO_CLAUDE_BIN": str(fake),
        "ANTHROPIC_API_KEY": fixture_value,
        "FAKE_ROLE_SECRET": str(uuid4()),
        "ANTHROPIC_BASE_URL": "http://example.invalid",
        "CLAUDE_CODE_USE_BEDROCK": "1",
        "GH_TOKEN": str(uuid4()),
    }
    args = claude.command(c.profile, c.cwd)
    assert all(fixture_value not in arg for arg in args)
    run = subprocess.run(
        args,
        cwd=c.cwd,
        env=env,
        input="synthetic task",
        capture_output=True,
        check=True,
        text=True,
        timeout=8,
    )
    selected, c.capture = map(json.loads, run.stdout.splitlines())
    assert selected == {"type": "neo.claude_role", "model": "opus"}


@then("it reads the prompt from stdin with no tools, MCP, plugins or user settings")
def tools(c):
    args = c.capture["argv"]
    assert c.capture["stdin"] == "synthetic task"
    assert (
        args[args.index("--tools") + 1]
        == args[args.index("--setting-sources") + 1]
        == ""
    )
    assert args[args.index("--disallowedTools") + 1] == "*"
    assert (
        args[args.index("--model") + 1] == "opus"
        and args[args.index("--max-turns") + 1] == "1"
    )
    assert {
        "--bare",
        "--strict-mcp-config",
        "--no-session-persistence",
        "--restricted",
    } <= set(args)
    settings = json.loads(args[args.index("--settings") + 1])
    assert settings["enabledPlugins"] and not any(settings["enabledPlugins"].values())
    assert not settings["switchModelsOnFlag"] and not settings["fallbackModel"]


@then("its child environment contains only allowed runtime values and credentials")
def env(c):
    assert c.capture["fixture_key"]
    # Python also sets LC_CTYPE when the fake executable coerces its legacy C locale.
    assert set(c.capture["env_keys"]) <= {
        "ANTHROPIC_API_KEY",
        "HOME",
        "PATH",
        "TMPDIR",
        "LC_CTYPE",
        "CLAUDE_AGENT_SDK_DISABLE_BUILTIN_AGENTS",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
    }


@given("one initialized Opus turn with one assistant answer and a success result")
def success(c):
    path = Path(__file__).resolve().parents[1] / "synthetic-cli.ndjson"
    c.records = list(map(json.loads, path.read_text().splitlines()))


@given("a Claude transcript with {condition}")
def failure(c, condition):
    success(c)
    _profile, init, answer, done = c.records
    if condition == "an error result":
        done["is_error"] = True
    elif condition == "a refusal":
        done["stop_reason"] = "refusal"
    elif condition == "a tool use":
        answer["message"]["content"].append({"type": "tool_use", "name": "Bash"})
    elif condition == "a loaded MCP server":
        init["mcp_servers"] = ["unexpected"]
    elif condition == "a loaded plugin":
        init["plugins"] = ["unexpected"]
    elif condition == "a fallback model":
        answer["message"]["model"] = "claude-opus-4-8"
    elif condition == "missing completion":
        c.records.pop()
    elif condition == "extra output":
        c.records.append(done)
    elif condition == "conflicting sessions":
        done["session_id"] = "other"
    else:
        raise AssertionError(condition)


@when("the transcript is checked")
def parse(c):
    stream = io.BytesIO(("\n".join(map(json.dumps, c.records)) + "\n").encode())
    try:
        c.receipt = claude.result(stream)
    except ValueError as error:
        c.error = str(error)


@then("the receipt names the actual answering model, session and output")
def receipt(c):
    assert c.receipt == {
        "thread": c.records[1]["session_id"],
        "output": "Fixture verified.",
        "reported_model": "claude-opus-5-5",
    }


@then("the role is blocked")
def blocked(c):
    assert c.error and not hasattr(c, "receipt")
