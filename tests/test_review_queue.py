import pytest

from csagent.deps import Deps
from csagent.ingress.simulator import send_email_fixture
from csagent.models import TriageAnnotation
from csagent.workflow.orchestrator import process_inbound
from tests.support import ScriptedLlmSource, text_part, tool_call_part
from tests.test_agent_turn import fake_judge

pytestmark = pytest.mark.localstack

PAD = " Extra reviewer context to satisfy the length rule, kept quite boring."


def legit(subject, body):
    return TriageAnnotation(category="legit", confidence=0.99, language="en")


@pytest.fixture
def deps(localstack, tmp_path):
    from csagent.stores.fixtures import seed_all
    seed_all(localstack)
    d = Deps.default()
    d.cfg.sessions_dir = str(tmp_path)
    from tests.test_agent_turn import StubRetriever
    d.retriever = StubRetriever()
    return d


async def queue_one(deps):
    key = send_email_fixture("fixtures/emails/wismo_shipped.eml")
    llm = ScriptedLlmSource(script=[
        [tool_call_part("c1", "lookup_order", {"order_id": "O-1001"})],
        [text_part("Sorry about the wait. Your table is in transit near Denver [1]." + PAD * 3)],
    ], input_tokens=10, output_tokens=5)
    return await process_inbound(key, deps, llm_source=llm, judge_fn=fake_judge, triage_fn=legit)


async def test_draft_is_queued_with_flags_and_token(deps):
    case, result = await queue_one(deps)
    assert deps.cases.get(case.case_id).status == "pending_review"
    item = deps.reviews.get(case.case_id)
    assert item is not None and item.status == "pending_review"
    assert item.draft_body == result.draft_body
    assert item.callback_token
    assert item.flags == []                       # clean draft, clean report


async def test_failed_checks_become_flags(deps):
    from csagent.models import AgentResult, GuardrailCheckResult, GuardrailReport
    from csagent.workflow.orchestrator import derive_flags
    result = AgentResult(
        outcome="draft", draft_body="x",
        guardrail_report=GuardrailReport(
            results=[GuardrailCheckResult(name="groundedness", passed=False)],
            needs_attention=True),
        triage=TriageAnnotation(category="legit", confidence=1.0, flags=["pii:credit_card"]),
    )
    assert derive_flags(result) == ["groundedness", "pii:credit_card"]


async def test_review_item_carries_triage(deps):
    case, _ = await queue_one(deps)
    item = deps.reviews.get(case.case_id)
    assert item.triage is not None
    assert item.triage.category == "legit"


async def test_list_pending_oldest_first(deps):
    c1, _ = await queue_one(deps)
    c2, _ = await queue_one(deps)
    pending_ids = [i.case_id for i in deps.reviews.list_pending()]
    assert pending_ids.index(c1.case_id) < pending_ids.index(c2.case_id)


async def test_usage_reaches_review_item(deps):
    case, result = await queue_one(deps)
    item = deps.reviews.get(case.case_id)
    assert result.usage["agent"].input_tokens == 20   # two dispatches × 10
    assert item.usage == result.usage
