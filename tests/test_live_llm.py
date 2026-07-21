"""End-to-end smoke tests against a REAL LLM provider, on a cheap model.

These assert ONLY on the shape of the pipeline's output — that the plumbing
(LiteLLM -> Anthropic, the tool loop, guardrails, and the redraft path) runs end
to end and returns well-formed objects. They never assert on model wording or
judge scores, which are nondeterministic. Gold-data quality (does the model get
the *right* answer?) is measured separately by ``evals/run.py``, which produces
a report and never fails a test suite.

Run on the cheap model (Haiku) so the smoke stays inexpensive:
    pytest -m live tests/test_live_llm.py -v
Requires: LocalStack up, fixtures seeded, the KB index built
(python -m csagent.retrieval.build), and ANTHROPIC_API_KEY set."""
import pytest

from csagent.deps import Deps
from csagent.ingress.simulator import send_email_fixture
from csagent.models import AgentResult
from csagent.workflow.orchestrator import process_decision, process_inbound

pytestmark = [pytest.mark.localstack, pytest.mark.live]

# Live smokes verify plumbing, not answer quality, so they run on the cheapest
# model over the direct-Anthropic path regardless of the ambient config.
HAIKU = "claude-haiku-4-5"


def _cheap_deps(tmp_path) -> Deps:
    deps = Deps.default()
    deps.cfg.llm_provider = "anthropic"
    deps.cfg.anthropic_model_id = HAIKU
    deps.cfg.sessions_dir = str(tmp_path)
    return deps


async def test_pipeline_produces_well_formed_result(localstack, tmp_path):
    """A WISMO email drives the full live pipeline to a shaped AgentResult."""
    from csagent.stores.fixtures import seed_all
    seed_all(localstack)
    deps = _cheap_deps(tmp_path)
    key = send_email_fixture("fixtures/emails/wismo_shipped.eml")
    _, result = await process_inbound(key, deps)

    assert isinstance(result, AgentResult)
    assert result.outcome in ("draft", "escalate")          # valid literal
    assert isinstance(result.tool_trace, list)              # tool loop wired
    assert isinstance(result.citations, list)

    if result.outcome == "draft":
        # A draft is produced, guardrails ran, and judge scores are well-typed
        # (float-or-None) — never the crash sentinel a broken judge would leave.
        assert isinstance(result.draft_body, str) and result.draft_body.strip()
        by_name = {r.name: r for r in result.guardrail_report.results}
        assert {"groundedness", "tone"} <= by_name.keys()
        for name in ("groundedness", "tone"):
            score = by_name[name].score
            assert score is None or isinstance(score, float)


async def test_reject_produces_pending_review_redraft(localstack, tmp_path):
    """Rejecting a draft with notes re-runs the agent and returns a fresh,
    non-empty draft in pending_review — the redraft seam, shape only."""
    from csagent.stores.fixtures import seed_all
    seed_all(localstack)
    deps = _cheap_deps(tmp_path)
    key = send_email_fixture("fixtures/emails/wismo_shipped.eml")
    case, first = await process_inbound(key, deps)
    if first.outcome != "draft":
        pytest.skip("model escalated instead of drafting; redraft path N/A this run")

    updated = await process_decision(
        case.case_id, "reject", deps,
        notes="Please add more detail about the current tracking status.")

    assert updated.status == "pending_review"
    assert updated.turn_count > case.turn_count            # another turn ran
    revised = deps.reviews.get(case.case_id).draft_body
    assert isinstance(revised, str) and revised.strip()


def test_converse_json_live_returns_object():
    """The judges/triage one-shot JSON path works against the live provider."""
    from csagent.config import Config
    from csagent.llm import converse_json

    cfg = Config()
    cfg.llm_provider = "anthropic"
    cfg.anthropic_model_id = HAIKU
    verdict = converse_json(
        'Reply with ONLY this JSON and nothing else: {"ok": true}',
        system="You reply with JSON only.", cfg=cfg)
    assert isinstance(verdict, dict) and isinstance(verdict.get("ok"), bool)
