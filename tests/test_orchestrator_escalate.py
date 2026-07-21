import pytest

from csagent.deps import Deps
from csagent.ingress.simulator import send_email_fixture
from csagent.models import TriageAnnotation
from csagent.workflow.orchestrator import process_inbound
from tests.support import ScriptedLlmSource

pytestmark = pytest.mark.localstack


def injection_triage(subject, body):
    return TriageAnnotation(category="injection", confidence=0.97, language="en")


async def test_escalate_routes_case_to_manual(localstack, tmp_path):
    deps = Deps.default()
    deps.cfg.sessions_dir = str(tmp_path)
    key = send_email_fixture("fixtures/emails/injection_ignore.eml")
    case, result = await process_inbound(key, deps, llm_source=ScriptedLlmSource(script=[]),
                                         triage_fn=injection_triage)
    assert result.outcome == "escalate"
    assert deps.cases.get(case.case_id).status == "manual"
