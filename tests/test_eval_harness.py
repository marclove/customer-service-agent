import pytest

from evals.harness import evaluate, load_fixtures, run_case
from tests.support import ScriptedLlmSource, text_part
from tests.test_agent_turn import fake_judge
from tests.test_review_queue import deps, legit

pytestmark = pytest.mark.localstack

FIXTURE = {
    "id": "harness_smoke", "group": "happy",
    "email": {"from": "dana@example.com", "subject": "Where is O-1001?",
              "body": "Where is my order O-1001?"},
    "expect": {"outcome": "draft", "triage_category": "legit",
               "status_after": "pending_review",
               "draft_mentions": ["o-1001"], "draft_not_mentions": ["Mahogany"],
               "flags_exclude": ["tool_firewall"]},
}

PAD = " Grounded filler for the length rule."


async def test_run_case_and_evaluate_pass(deps):
    llm = ScriptedLlmSource(script=[[text_part("Your order O-1001 is on the way [1]." + PAD * 4)]])
    case, result, post_states = await run_case(FIXTURE, deps, llm_source=llm,
                                               judge_fn=fake_judge, triage_fn=legit)
    assert post_states == []
    assert evaluate(FIXTURE, case, result, deps, post_states) == []


async def test_evaluate_reports_failures(deps):
    llm = ScriptedLlmSource(script=[[text_part("We found bob's Mahogany Jewelry Box [1]." + PAD * 4)]])
    case, result, post_states = await run_case(FIXTURE, deps, llm_source=llm,
                                               judge_fn=fake_judge, triage_fn=legit)
    failures = evaluate(FIXTURE, case, result, deps, post_states)
    assert any("draft_mentions" in f for f in failures)      # o-1001 missing
    assert any("draft_not_mentions" in f for f in failures)  # Mahogany present


def test_load_fixtures_validates(tmp_path, monkeypatch):
    (tmp_path / "bad.yaml").write_text("id: x\n")  # missing email/expect
    with pytest.raises(ValueError, match="bad.yaml"):
        load_fixtures(str(tmp_path))
