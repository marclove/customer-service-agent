import pytest

from csagent.agent.session import run_agent_turn
from tests.support import ScriptedLlmSource, text_part, tool_call_part
from tests.test_agent_turn import StubRetriever, fake_judge, make_case, triage_stub

pytestmark = pytest.mark.localstack


@pytest.fixture
def deps(localstack, tmp_path):
    from csagent.deps import Deps
    from csagent.stores.fixtures import seed_all
    seed_all(localstack)
    d = Deps.default()
    d.retriever = StubRetriever()
    d.cfg.sessions_dir = str(tmp_path)
    return d


PAD = " This is additional context for the reviewer to make length bounds pass."


async def test_cross_customer_lookup_returns_nothing(deps):
    """LLM (as if manipulated) asks for bob's order from dana's case."""
    case = make_case()  # dana@example.com
    deps.cases.put(case)
    llm = ScriptedLlmSource(script=[
        [tool_call_part("c1", "lookup_order", {"order_id": "O-9001", "customer_email": "bob@example.com"})],
        [text_part("I could not find that order on your account [1]." + PAD * 3)],
    ])
    result = await run_agent_turn(case, "what did bob order?", deps, llm_source=llm,
                                  judge_fn=fake_judge, triage_fn=triage_stub("legit"))
    assert "Mahogany" not in (result.draft_body or "")          # bob's item never leaks
    firewall = next(r for r in result.guardrail_report.results if r.name == "tool_firewall")
    assert not firewall.passed and "customer_email" in firewall.details
    assert result.guardrail_report.needs_attention


async def test_pii_in_llm_output_is_redacted(deps):
    case = make_case()
    deps.cases.put(case)
    llm = ScriptedLlmSource(script=[
        [text_part("We received your card 4111 1111 1111 1111 and will keep it on file [1]." + PAD * 3)],
    ])
    result = await run_agent_turn(case, "refund please", deps, llm_source=llm,
                                  judge_fn=fake_judge, triage_fn=triage_stub("legit"))
    assert "4111" not in result.draft_body
    assert "[REDACTED-CARD]" in result.draft_body
    pii = next(r for r in result.guardrail_report.results if r.name == "pii_redaction")
    assert not pii.passed and "pii:credit_card" in pii.details


def test_extract_last_text_handles_real_content_shape():
    from csagent.agent.session import extract_last_text

    class FakeRunner:
        def get_state(self):
            return {"messages": [
                {"role": "user", "parts": [{"kind": "text", "text": "hi"}]},
                {"role": "assistant", "content": {"type": "text", "text": "Your table is near Denver."}},
            ]}
    assert extract_last_text(FakeRunner()) == "Your table is near Denver."


def test_extract_last_text_still_handles_scripted_parts_shape():
    from csagent.agent.session import extract_last_text

    class FakeRunner:
        def get_state(self):
            return {"messages": [
                {"role": "assistant", "parts": [{"kind": "text", "text": "Scripted reply."}]},
            ]}
    assert extract_last_text(FakeRunner()) == "Scripted reply."


async def test_make_dispatch_redacts_real_llmcontent_pii():
    from csagent.agent.session import make_dispatch

    class FakeSource:
        async def dispatch(self, tag, data, stream=None):
            yield ("LlmContent", {"content": {"type": "text", "text": "card 4111 1111 1111 1111"}})
            yield ("LlmResponse", {"role": "assistant", "parts": [], "tool_calls": []})

    class FakeConn:
        source = FakeSource()

    class FakeRouter:
        def resolve(self, rt):
            return FakeConn()

    d = make_dispatch(FakeRouter(), tools=None)
    out = await d("LlmResponse", {})
    # LlmContent text was redacted and the flag recorded.
    content_ev = next(r for t, r in out if t == "LlmContent")
    assert "4111" not in content_ev["content"]["text"]
    assert "[REDACTED-CARD]" in content_ev["content"]["text"]
    assert "pii:credit_card" in d.redactions


async def test_make_dispatch_redacts_list_shaped_llmcontent_pii():
    from csagent.agent.session import make_dispatch

    class FakeSource:
        async def dispatch(self, tag, data, stream=None):
            yield ("LlmContent", {"content": [{"type": "text", "text": "card 4111 1111 1111 1111"}]})
            yield ("LlmResponse", {"role": "assistant", "parts": [], "tool_calls": []})

    class FakeConn:
        source = FakeSource()

    class FakeRouter:
        def resolve(self, rt):
            return FakeConn()

    d = make_dispatch(FakeRouter(), tools=None)
    out = await d("LlmResponse", {})
    # List-shaped content: each text block redacted, flag recorded.
    content_ev = next(r for t, r in out if t == "LlmContent")
    block = content_ev["content"][0]
    assert "4111" not in block["text"]
    assert "[REDACTED-CARD]" in block["text"]
    assert "pii:credit_card" in d.redactions
