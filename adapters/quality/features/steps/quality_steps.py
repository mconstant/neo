from behave import given, when, then
from fixture import transition


@given("the job accepts a start and then a stop")
def stopped(context):
    context.state = transition(transition("queued", "start"), "stop")
    assert context.state == "stopped"


@when("the start event is delivered again")
def duplicate(context):
    context.state = transition(context.state, "start")


@then("the displayed state remains stopped")
def remains(context):
    assert context.state == "stopped", f"Actual state: {context.state}"
