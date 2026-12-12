"""Codex CLI text-only role adapter."""

import json


def command(profile, cwd):
    args = [
        "codex",
        "exec",
        "--ignore-user-config",
        "--ignore-rules",
        "--ephemeral",
        "--skip-git-repo-check",
        "-s",
        "read-only",
        "-c",
        'approval_policy="never"',
    ]
    for flag in ("apps", "plugins", "shell_tool", "multi_agent", "in_app_browser"):
        args.extend(["--disable", flag])
    if profile["model"] is not None:
        args.extend(["--model", profile["model"]])
    return [*args, "--json", "-"]


def result(stream):
    session = None
    output = None
    completed = False
    for line in stream:
        event = json.loads(line)
        if event["type"] in ("turn.failed", "error"):
            raise ValueError("Codex did not complete the turn")
        if event["type"] == "thread.started":
            session = event["thread_id"]
        if event["type"] == "item.completed":
            item = event["item"]
            if item["type"] == "agent_message":
                output = item["text"]
            elif item["type"] not in ("reasoning", "plan_update"):
                raise ValueError("unexpected tool activity in text-only role")
        if event["type"] == "turn.completed":
            completed = True
    if not (session and completed and isinstance(output, str) and output.strip()):
        raise ValueError("incomplete Codex event stream")
    return {"thread": session, "output": output, "reported_model": None}
