import json

import pytest

from csagent.config import aws_client
from csagent.egress.sender import archive_outbound, edit_distance, ensure_sender_identity, send_reply
from csagent.models import Case

pytestmark = pytest.mark.localstack


def make_case():
    import uuid
    return Case(case_id=f"C-{uuid.uuid4().hex[:8]}", customer_email="dana@example.com",
                subject="Where is my order O-1001?", raw_email_ref="inbound/x.eml")


def test_send_and_archive_roundtrip(localstack):
    ensure_sender_identity(localstack)
    case = make_case()
    message_id = send_reply(case, "Your table is on the way.", localstack)
    assert message_id
    key = archive_outbound(case, "Your table is on the way.", message_id, localstack)
    obj = aws_client("s3").get_object(Bucket="cs-outbound-archive", Key=key)
    record = json.loads(obj["Body"].read())
    assert record["to"] == "dana@example.com"
    assert record["subject"] == "Re: Where is my order O-1001?"
    assert record["ses_message_id"] == message_id


def test_edit_distance():
    assert edit_distance("same text", "same text") == 0.0
    assert edit_distance("", "") == 0.0
    d = edit_distance("The quick brown fox.", "The slow brown fox.")
    assert 0.0 < d < 0.5
    assert edit_distance("abc", "xyz") > 0.9
