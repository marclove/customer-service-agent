import json

import pytest

from csagent.config import aws_client
from csagent.workflow.orchestrator import process_decision
from tests.test_review_queue import deps, legit, queue_one

pytestmark = pytest.mark.localstack


async def test_approve_sends_and_archives(deps):
    case, result = await queue_one(deps)
    updated = await process_decision(case.case_id, "approve", deps)
    assert updated.status == "closed"
    assert updated.outbound_ref.startswith(f"outbound/{case.case_id}/")
    record = json.loads(aws_client("s3").get_object(
        Bucket="cs-outbound-archive", Key=updated.outbound_ref)["Body"].read())
    assert record["body"] == result.draft_body
    assert deps.reviews.get(case.case_id).edit_distance == 0.0


async def test_edit_sends_edited_body_and_records_distance(deps):
    case, result = await queue_one(deps)
    edited = result.draft_body.replace("Denver", "the Denver hub")
    updated = await process_decision(case.case_id, "edit", deps, edited_body=edited)
    record = json.loads(aws_client("s3").get_object(
        Bucket="cs-outbound-archive", Key=updated.outbound_ref)["Body"].read())
    assert record["body"] == edited
    d = deps.reviews.get(case.case_id).edit_distance
    assert d is not None and 0.0 < d < 0.2
