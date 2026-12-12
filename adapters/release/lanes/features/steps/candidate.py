from pathlib import Path
import sys
from behave import given, when, then
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from candidate import Blocked, evidence

@given("a successful candidate with an available archive")
def setup(c):
    c.sha="a"*40
    c.branch="beta/voice"
    c.repo="example/app"
    c.run=dict(id=1,run_attempt=1,repository={"full_name":c.repo},head_repository={"full_name":c.repo},
               head_sha=c.sha,head_branch=c.branch,path=".github/workflows/candidate.yml",event="push",
               status="completed",conclusion="success",html_url="https://example.invalid/run/1")
    c.jobs=[dict(name=n,status="completed",conclusion="success") for n in ("qa","package")]
    c.archive=dict(name=f"beta-{c.sha}-1",expired=False,digest="sha256:"+"b"*64,id=2)
    c.base=None

@when("the beta is inspected")
def inspect(c):
    try:
        c.receipt=evidence(c.repo,c.branch,c.sha,["qa"],c.run,c.jobs,[c.archive],c.base)
    except Blocked:
        c.receipt=None

@when("the candidate has {problem}")
def change(c,problem):
    if problem=="another revision": c.run["head_sha"]="b"*40
    elif problem=="another repository": c.run["head_repository"]={"full_name":"elsewhere/app"}
    elif problem=="a disabled package gate": c.jobs[1]["conclusion"]="skipped"
    elif problem=="a failed test gate": c.jobs[0]["conclusion"]="failure"
    elif problem=="an expired archive": c.archive["expired"]=True
    elif problem=="an unverified digest": c.archive["digest"]=None
    elif problem=="an outdated base": c.base="behind"
    elif problem=="a main branch source": c.branch=c.run["head_branch"]="main"
    else: raise AssertionError(problem)
    inspect(c)

@then("its immutable archive is eligible for tester distribution")
def verified(c):
    assert c.receipt["sha"]==c.sha and c.receipt["artifact"]==2 and c.receipt["digest"]==c.archive["digest"]

@then("promotion is blocked")
def blocked(c):
    assert c.receipt is None
