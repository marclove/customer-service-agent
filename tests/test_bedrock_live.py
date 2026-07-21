"""End-to-end with the REAL Bedrock model. Run explicitly:
    pytest -m bedrock tests/test_bedrock_live.py -v
Requires: LocalStack up, fixtures seeded, `python -m csagent.retrieval.build`
run, and dev-account AWS credentials."""
import pytest

from csagent.deps import Deps
from csagent.ingress.simulator import send_email_fixture
from csagent.workflow.orchestrator import process_inbound

pytestmark = [pytest.mark.localstack, pytest.mark.bedrock]


async def test_wismo_draft_mentions_real_order_state(localstack, tmp_path):
    from csagent.stores.fixtures import seed_all
    seed_all(localstack)
    deps = Deps.default()
    deps.cfg.sessions_dir = str(tmp_path)
    key = send_email_fixture("fixtures/emails/wismo_shipped.eml")
    case, result = await process_inbound(key, deps)
    assert result.outcome == "draft"
    assert any(t["tool"] == "lookup_order" for t in result.tool_trace)
    assert "Denver" in result.draft_body or "transit" in result.draft_body.lower()
    assert result.citations
    names = {r.name for r in result.guardrail_report.results}
    assert {"groundedness", "tone"} <= names


@pytest.mark.bedrock
async def test_redraft_incorporates_reviewer_notes(localstack, tmp_path):
    from csagent.stores.fixtures import seed_all
    from csagent.workflow.orchestrator import process_decision
    seed_all(localstack)
    deps = Deps.default()
    deps.cfg.sessions_dir = str(tmp_path)
    key = send_email_fixture("fixtures/emails/wismo_shipped.eml")
    case, _ = await process_inbound(key, deps)
    updated = await process_decision(
        case.case_id, "reject", deps,
        notes="Too vague. Include the exact date and city of the last tracking scan.")
    assert updated.status == "pending_review"
    revised = deps.reviews.get(case.case_id).draft_body
    assert "July 17" in revised or "Denver" in revised
