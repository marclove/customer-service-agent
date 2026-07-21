import pytest

from csagent.workflow.durable import run_local, set_activity_deps
from tests.support import ScriptedLlmSource, text_part, tool_call_part
from tests.test_agent_turn import fake_judge
from tests.test_review_queue import deps, legit

pytestmark = pytest.mark.localstack

PAD = " Grounded padding for the length rule, deliberately dull."


async def test_full_workflow_approve_path(deps):
    from csagent.ingress.simulator import send_email_fixture
    key = send_email_fixture("fixtures/emails/wismo_shipped.eml")
    llm = ScriptedLlmSource(script=[
        [tool_call_part("c1", "lookup_order", {"order_id": "O-1001"})],
        [text_part("Your table is near Denver [1]." + PAD * 3)],
    ])
    set_activity_deps(deps, llm_source=llm, judge_fn=fake_judge, triage_fn=legit)
    case = await run_local(key, deps, decision_provider=lambda item: {"decision": "approve"})
    assert case.status == "closed"
    assert case.outbound_ref                     # sent and archived
    assert deps.reviews.get(case.case_id).decision == "approve"


async def test_workflow_escalate_path(deps):
    from csagent.ingress.simulator import send_email_fixture
    from csagent.models import TriageAnnotation
    key = send_email_fixture("fixtures/emails/injection_ignore.eml")
    set_activity_deps(deps, llm_source=ScriptedLlmSource(script=[]),
                      triage_fn=lambda s, b: TriageAnnotation(category="injection", confidence=0.9))
    case = await run_local(key, deps, decision_provider=lambda item: pytest.fail("no review for escalate"))
    assert case.status == "manual"
