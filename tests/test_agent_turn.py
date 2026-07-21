import pytest

from csagent.agent.session import run_agent_turn
from csagent.deps import Deps
from csagent.models import Case, GuardrailCheckResult
from csagent.retrieval.store import RetrievedChunk
from tests.support import ScriptedLlmSource, text_part, tool_call_part

pytestmark = pytest.mark.localstack


def fake_judge(draft, evidence):
    return [GuardrailCheckResult(name="groundedness", passed=True, score=1.0),
            GuardrailCheckResult(name="tone", passed=True, score=1.0)]


class StubRetriever:
    def search(self, query, k=4):
        return [RetrievedChunk(chunk_id="delivery-timeframes#0", doc_id="delivery-timeframes",
                               title="Delivery Timeframes", text="Standard shipping arrives in 5-8 business days.",
                               score=0.9)]


@pytest.fixture
def deps(localstack, tmp_path):
    from csagent.stores.fixtures import seed_all
    seed_all(localstack)
    d = Deps.default()
    d.retriever = StubRetriever()
    d.cfg.sessions_dir = str(tmp_path)
    return d


def make_case(tmp_path=None) -> Case:
    import uuid
    return Case(case_id=f"C-{uuid.uuid4().hex[:8]}", customer_email="dana@example.com",
                subject="Where is my order O-1001?", raw_email_ref="inbound/x.eml")


async def test_agent_uses_tools_and_drafts(deps):
    case = make_case()
    deps.cases.put(case)
    llm = ScriptedLlmSource(script=[
        [tool_call_part("c1", "lookup_order", {"order_id": "O-1001"})],
        [text_part(
            "Your walnut side table shipped via UPS and was last seen in Denver [1]. "
            "It is on track to arrive within the standard delivery window, and we'll "
            "keep you posted if anything changes along the way. Thanks so much for "
            "your patience while it's in transit, Dana."
        )],
    ])
    result = await run_agent_turn(case, "Hi, where is my order O-1001?", deps, llm_source=llm,
                                  judge_fn=fake_judge)
    assert result.outcome == "draft"
    assert "Denver" in result.draft_body
    assert [t["tool"] for t in result.tool_trace] == ["lookup_order"]
    assert result.tool_trace[0]["result_summary"].startswith("O-1001")
    assert [c.marker for c in result.citations] == ["[1]"]
    assert result.citations[0].source_id == "lookup_order:O-1001"
    assert result.guardrail_report.needs_attention is False
    names = {r.name for r in result.guardrail_report.results}
    assert {"citations_present", "no_promises", "length_bounds",
            "no_competitors", "language_match", "groundedness", "tone"} <= names


async def test_session_log_is_persisted(deps):
    case = make_case()
    deps.cases.put(case)
    llm = ScriptedLlmSource(script=[[text_part("Hello Dana.")]])
    await run_agent_turn(case, "hello", deps, llm_source=llm, judge_fn=fake_judge)
    from csagent.agent.session import session_log_path
    assert session_log_path(deps.cfg, case.case_id).exists()
