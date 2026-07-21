import json

import pytest

from csagent.workflow.orchestrator import MAX_TURNS, process_decision
from tests.support import ScriptedLlmSource, text_part
from tests.test_agent_turn import fake_judge
from tests.test_review_queue import deps, legit, queue_one

pytestmark = pytest.mark.localstack

PAD = " Additional grounded detail for the reviewer, repeated to satisfy length."


async def test_reject_produces_revised_draft_on_same_session(deps):
    case, first = await queue_one(deps)
    revision = "Revised: your table left Denver on July 17 [1]." + PAD * 3
    llm2 = ScriptedLlmSource(script=[[text_part(revision)]])
    updated = await process_decision(
        case.case_id, "reject", deps, notes="Mention the July 17 Denver scan date.",
        llm_source=llm2, judge_fn=fake_judge)
    assert updated.status == "pending_review"
    assert updated.turn_count == 2
    item = deps.reviews.get(case.case_id)
    assert item.status == "pending_review"
    assert item.draft_body.startswith("Revised:")
    # Same session: the redraft turn's LLM request carries the prior draft.
    ctx = json.dumps(llm2.requests[-1])
    assert "Denver" in ctx and "Mention the July 17" in ctx


async def test_reject_cap_routes_to_manual(deps):
    case, _ = await queue_one(deps)
    for i in range(2):  # two allowed redrafts
        llm = ScriptedLlmSource(script=[[text_part(f"Redraft {i} [1]." + PAD * 3)]])
        await process_decision(case.case_id, "reject", deps, notes="again",
                               llm_source=llm, judge_fn=fake_judge)
    assert deps.cases.get(case.case_id).turn_count == MAX_TURNS
    # third reject exceeds the cap: no LLM call, straight to manual
    llm_never = ScriptedLlmSource(script=[])
    updated = await process_decision(case.case_id, "reject", deps, notes="enough",
                                     llm_source=llm_never, judge_fn=fake_judge)
    assert updated.status == "manual"
    assert llm_never.requests == []


async def test_new_review_item_gets_fresh_token(deps):
    case, _ = await queue_one(deps)
    token1 = deps.reviews.get(case.case_id).callback_token
    llm = ScriptedLlmSource(script=[[text_part("Redraft [1]." + PAD * 3)]])
    await process_decision(case.case_id, "reject", deps, notes="n",
                           llm_source=llm, judge_fn=fake_judge)
    assert deps.reviews.get(case.case_id).callback_token != token1
