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
    state = "thread"
    for line in stream:
        event = json.loads(line)
        if not isinstance(event, dict):
            raise ValueError("invalid Codex event")
        kind = event.get("type")
        if state == "thread" and kind == "thread.started":
            session = event.get("thread_id")
            if not isinstance(session, str) or not session.strip():
                raise ValueError("invalid Codex thread")
            state = "turn"
        elif state == "turn" and kind == "turn.started":
            state = "active"
        elif state == "active" and kind in (
            "item.started",
            "item.updated",
            "item.completed",
        ):
            item = event.get("item")
            if not isinstance(item, dict) or item.get("type") not in (
                "agent_message",
                "reasoning",
                "plan_update",
            ):
                raise ValueError("unexpected tool activity in text-only role")
            if item["type"] == "agent_message" and kind == "item.completed":
                output = item.get("text")
        elif state == "active" and kind == "turn.completed":
            state = "done"
        else:
            raise ValueError("unexpected Codex event or turn boundary")
    if state != "done" or not isinstance(output, str) or not output.strip():
        raise ValueError("incomplete Codex event stream")
    return {"thread": session, "output": output, "reported_model": None}
