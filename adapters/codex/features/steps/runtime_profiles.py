import json
from unittest.mock import patch

from behave import then, when
from control import Blocked

DEFAULT = {"host": "codex", "provider": "openai", "model": None}


def configure(c, selected, grants):
    path = c.root / "one.json"
    policy = json.loads(path.read_text())
    policy["runtime"] = {
        "profiles": {
            name: {**DEFAULT, "model": name} for name in ("one-model", "two-model")
        },
        "roles": {"plan": selected, "review": selected},
        "grants": {"tester": grants},
    }
    path.write_text(json.dumps(policy))


def complete(project, request, role, cmd, cwd, source, out, seconds, **kwargs):
    assert kwargs["authorized"]()
    events = [
        {"type": "thread.started", "thread_id": "fixture-session"},
        {"type": "turn.started"},
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": "fixture plan"},
        },
        {"type": "turn.completed"},
    ]
    out.write("".join(json.dumps(event) + "\n" for event in events).encode())


@when("the legacy planner returns a completed synthetic turn")
def default(c):
    with patch.object(c.ctrl, "supervise", side_effect=complete):
        c.receipt = c.ctrl.worker("one", "checks", "plan")


@then("its evidence identifies the default Codex host and the same project revision")
def legacy(c):
    assert c.receipt["runtime"] == DEFAULT and c.receipt["revision"] == c.job["base"]
    assert (
        c.receipt["thread"] == "fixture-session"
        and c.receipt["output"] == "fixture plan"
    )


@when("a configured profile is selected without the actor's routing grant")
def deny(c):
    configure(c, "two-model", ["one-model"])
    with patch.object(c.ctrl, "supervise") as spawn:
        try:
            c.ctrl.worker("one", "checks", "plan")
        except ValueError as error:
            c.denial = str(error)
        c.calls = spawn.call_count


@then("no worker process starts and the command is blocked")
def blocked(c):
    assert c.calls == 0 and "lacks permission" in c.denial


@when("two explicitly approved model profiles run the same plan")
def switch(c):
    c.receipts = []
    names = ["one-model", "two-model"]
    with patch.object(c.ctrl, "supervise", side_effect=complete) as spawn:
        for name in names:
            configure(c, name, names)
            receipt = c.ctrl.worker("one", "checks", "plan")
            assert receipt == c.ctrl.worker("one", "checks", "plan")
            c.receipts.append(receipt)
        c.calls = spawn.call_count
        for call, name in zip(spawn.call_args_list, names):
            argv = call.args[3]
            assert argv[argv.index("--model") + 1] == name


@then("each profile gets its own receipt bound to its requested model")
def receipt(c):
    assert c.calls == 2
    assert [r["runtime"]["model"] for r in c.receipts] == ["one-model", "two-model"]
    assert len({r["input_sha256"] for r in c.receipts}) == 2


@when("the configured host rejects its selected model")
def unavailable(c):
    configure(c, "one-model", ["one-model"])
    with patch.object(
        c.ctrl, "supervise", side_effect=Blocked("model unavailable")
    ) as spawn:
        try:
            c.ctrl.worker("one", "checks", "plan")
        except Blocked as error:
            c.error = str(error)
        c.calls = spawn.call_count


@then("the operation fails once without a fallback host or a successful receipt")
def failed(c):
    assert c.calls == 1 and "model unavailable" in c.error
    files = list(c.ctrl.state.glob("one.checks.plan.*.json"))
    assert len(files) == 1 and json.loads(files[0].read_text())["status"] == "failed"


@when("the project planner starts Codex in a disposable working directory")
def scratch(c):
    from hosts import codex

    c.argv = codex.command(DEFAULT, str(c.root))


@then("its SQLite and log paths are bound to that temporary directory")
def scratch_paths(c):
    assert "sqlite_home=" + json.dumps(str(c.root)) in c.argv
    assert "log_dir=" + json.dumps(str(c.root)) in c.argv


@when("a Codex stream contains {unexpected} before its final answer")
def bad_stream(c, unexpected):
    from hosts import codex

    extra = {
        "a started tool": {
            "type": "item.started",
            "item": {"type": "command_execution"},
        },
        "an updated tool": {
            "type": "item.updated",
            "item": {"type": "command_execution"},
        },
        "a second turn": {"type": "turn.started"},
        "an unknown event": {"type": "unknown"},
        "a premature completion": {"type": "turn.completed"},
    }
    stream = [
        {"type": "thread.started", "thread_id": "fixture"},
        {"type": "turn.started"},
        extra[unexpected],
        {"type": "item.completed", "item": {"type": "agent_message", "text": "answer"}},
        {"type": "turn.completed"},
    ]
    try:
        c.unexpected_receipt = codex.result(map(json.dumps, stream))
    except ValueError as error:
        c.protocol_denial = str(error)


@then("the text worker rejects the stream")
def rejected(c):
    assert getattr(c, "protocol_denial", "") and not hasattr(c, "unexpected_receipt")


@when("a project selects an approved text model for planning")
def effective_route(c):
    configure(c, "two-model", ["two-model"])
    with c.ctrl.db() as db:
        c.routes = c.ctrl.effective(db, "one").get("text_workers")


@then(
    "its effective configuration shows both roles and their actual host, provider and model"
)
def shown(c):
    expected = {
        "profile": "two-model",
        "host": "codex",
        "provider": "openai",
        "model": "two-model",
    }
    assert c.routes == {"plan": expected, "review": expected}


@when("the legacy reviewer and a configured model review the same task")
def review_profiles(c):
    c.requests = []

    def capture(project, request, role, cmd, cwd, source, out, seconds, **kwargs):
        c.requests.append(json.load(source))
        complete(project, request, role, cmd, cwd, source, out, seconds, **kwargs)

    with patch.object(c.ctrl, "supervise", side_effect=capture):
        c.default_review = c.ctrl.worker("one", "checks", "review")
        configure(c, "one-model", ["one-model"])
        c.named_review = c.ctrl.worker("one", "checks", "review")


@then("the same review contract is dispatched to both profiles with separate receipts")
def same_contract(c):
    assert len(c.requests) == 2 and c.requests[0] == c.requests[1]
    assert "residual risks" in c.requests[0]["contract"]
    assert c.default_review["runtime"] == DEFAULT
    assert c.named_review["runtime"]["model"] == "one-model"
    assert c.default_review["input_sha256"] != c.named_review["input_sha256"]
