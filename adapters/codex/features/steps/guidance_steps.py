from hashlib import sha256
from behave import given, when, then
from guidance import role_guidance


@given("a project with pinned optional planning guidance")
def project(c):
    c.skill_text = b"Keep the current file format."
    c.skill = c.root / "sample/SKILL.md"
    c.routes = {"sample": {"plan": {"path": "sample/SKILL.md",
                                    "sha256": sha256(c.skill_text).hexdigest()}}}


@when("planning guidance is requested with the feature {state}")
def request(c, state):
    if state == "enabled":
        c.skill.parent.mkdir()
        c.skill.write_bytes(c.skill_text)
    c.guidance = role_guidance(c.root, c.routes, {"sample": state}, "plan")


@then("the worker receives its baseline input")
def baseline(c):
    assert not c.guidance and not c.skill.exists()


@then("the worker receives the registered skill text and digest")
def enabled(c):
    assert c.guidance["sample"]["instructions"].encode() == c.skill_text
    assert c.guidance["sample"]["sha256"] == c.routes["sample"]["plan"]["sha256"]


@when("the installed skill changes after registration")
def change(c):
    c.skill.parent.mkdir()
    c.skill.write_text("different")


@then("a role using that skill is blocked before dispatch")
def blocked(c):
    try:
        role_guidance(c.root, c.routes, {"sample": "enabled"}, "plan")
    except ValueError as error:
        assert "differs" in str(error)
    else:
        raise AssertionError("modified guidance was loaded")
