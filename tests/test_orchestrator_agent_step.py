import pytest

from csagent.deps import Deps
from csagent.ingress.simulator import send_email_fixture
from csagent.models import GuardrailCheckResult, TriageAnnotation
from csagent.workflow.orchestrator import process_inbound
from tests.support import ScriptedLlmSource, text_part

pytestmark = pytest.mark.localstack


def fake_judge(draft, evidence):
    return [GuardrailCheckResult(name="groundedness", passed=True, score=1.0),
            GuardrailCheckResult(name="tone", passed=True, score=1.0)]


def fake_triage(subject, body):
    return TriageAnnotation(category="legit", confidence=0.95, language="en")


async def test_process_inbound_runs_agent_and_returns_result(localstack, tmp_path):
    from csagent.stores.fixtures import seed_all
    seed_all(localstack)
    key = send_email_fixture("fixtures/emails/wismo_shipped.eml")
    deps = Deps.default()
    deps.cfg.sessions_dir = str(tmp_path)
    llm = ScriptedLlmSource(script=[[text_part("Draft reply about O-1001.")]])
    case, result = await process_inbound(key, deps, llm_source=llm, judge_fn=fake_judge,
                                         triage_fn=fake_triage)
    assert result.outcome == "draft"
    assert "O-1001" in result.draft_body
    assert deps.cases.get(case.case_id).turn_count == 1
