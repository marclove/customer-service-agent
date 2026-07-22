"""TokenUsage model and its attachment points (AgentResult, ReviewItem)."""
from csagent.models import AgentResult, ReviewItem, TokenUsage


def test_token_usage_total_and_defaults():
    assert TokenUsage().total == 0
    assert TokenUsage(input_tokens=10, output_tokens=5).total == 15


def test_agent_result_usage_defaults_empty():
    assert AgentResult(outcome="escalate").usage == {}


def test_agent_result_usage_json_roundtrip():
    r = AgentResult(outcome="draft", draft_body="x",
                    usage={"agent": TokenUsage(input_tokens=10, output_tokens=5)})
    r2 = AgentResult.model_validate(r.model_dump(mode="json"))
    assert r2.usage["agent"].input_tokens == 10
    assert r2.usage["agent"].total == 15


def test_review_item_carries_usage():
    item = ReviewItem(case_id="C-1", draft_body="d", callback_token="t",
                      usage={"judge": TokenUsage(input_tokens=7, output_tokens=3)})
    assert ReviewItem.model_validate(item.model_dump(mode="json")).usage["judge"].total == 10
