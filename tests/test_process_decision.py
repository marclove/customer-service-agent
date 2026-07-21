import pytest

from csagent.workflow.orchestrator import process_decision
from tests.test_review_queue import deps, legit, queue_one  # reuse fixtures

pytestmark = pytest.mark.localstack


async def test_approve_closes_case(deps):
    case, _ = await queue_one(deps)
    updated = await process_decision(case.case_id, "approve", deps)
    assert updated.status == "closed"
    item = deps.reviews.get(case.case_id)
    assert item.status == "decided" and item.decision == "approve"


async def test_edit_records_edited_body(deps):
    case, _ = await queue_one(deps)
    await process_decision(case.case_id, "edit", deps, edited_body="Better text.")
    assert deps.reviews.get(case.case_id).edited_body == "Better text."


async def test_bad_callback_token_rejected(deps):
    case, _ = await queue_one(deps)
    with pytest.raises(ValueError):
        await process_decision(case.case_id, "approve", deps, callback_token="wrong")
