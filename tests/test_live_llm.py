"""End-to-end with a REAL LLM provider (Anthropic API by default). Run explicitly:
    pytest -m live tests/test_live_llm.py -v
Requires: LocalStack up, fixtures seeded, the KB index built
(python -m csagent.retrieval.build), and ANTHROPIC_API_KEY set (or
dev-account creds + LLM_PROVIDER=bedrock)."""
import pytest

from csagent.deps import Deps
from csagent.ingress.simulator import send_email_fixture
from csagent.workflow.orchestrator import process_inbound

pytestmark = [pytest.mark.localstack, pytest.mark.live]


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


@pytest.mark.live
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


def test_converse_json_live_returns_object():
    """The judges/triage one-shot path works against the live provider."""
    from csagent.llm import converse_json

    verdict = converse_json(
        'Reply with ONLY this JSON and nothing else: {"ok": true}',
        system="You reply with JSON only.",
    )
    assert isinstance(verdict, dict) and verdict.get("ok") is True
