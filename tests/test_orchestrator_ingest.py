import pytest

from csagent.deps import Deps
from csagent.ingress.simulator import send_email_fixture
from csagent.models import GuardrailCheckResult, TriageAnnotation
from csagent.workflow.orchestrator import process_inbound
from tests.support import ScriptedLlmSource, text_part

pytestmark = pytest.mark.localstack


def NullLlm():
    return ScriptedLlmSource(script=[[text_part("ok")]])


def fake_judge(draft, evidence):
    return [GuardrailCheckResult(name="groundedness", passed=True, score=1.0),
            GuardrailCheckResult(name="tone", passed=True, score=1.0)]


def fake_triage(subject, body):
    return TriageAnnotation(category="legit", confidence=0.95, language="en")


async def test_process_inbound_creates_case(localstack):
    key = send_email_fixture("fixtures/emails/wismo_shipped.eml")
    deps = Deps.default()
    case, _result = await process_inbound(key, deps, llm_source=NullLlm(), judge_fn=fake_judge,
                                          triage_fn=fake_triage)
    assert case.customer_email == "dana@example.com"
    assert case.subject == "Where is my order O-1001?"
    assert case.raw_email_ref == key
    assert case.status == "processing"
    stored = deps.cases.get(case.case_id)
    assert stored.case_id == case.case_id
    assert stored.customer_email == case.customer_email
    assert stored.subject == case.subject
    assert stored.raw_email_ref == case.raw_email_ref
