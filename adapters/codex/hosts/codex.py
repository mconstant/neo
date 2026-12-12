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
    # A long-lived operator database can already exceed the per-worker file limit.
    for key in ("sqlite_home", "log_dir"):
        args.extend(["-c", key + "=" + json.dumps(str(cwd))])
    args.extend(["-c", 'web_search="disabled"'])
    for flag in (
        "apps",
        "plugins",
        "hooks",
        "shell_tool",
        "multi_agent",
        "multi_agent_v2",
        "in_app_browser",
        "browser_use",
        "computer_use",
        "image_generation",
        "skill_search",
    ):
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
