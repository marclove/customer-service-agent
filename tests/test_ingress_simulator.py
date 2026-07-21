import pytest

from csagent.config import aws_client
from csagent.ingress.simulator import send_email_fixture

pytestmark = pytest.mark.localstack


def test_send_email_fixture_uploads_to_s3(localstack):
    key = send_email_fixture("fixtures/emails/wismo_shipped.eml")
    assert key.startswith("inbound/") and key.endswith(".eml")
    body = aws_client("s3").get_object(Bucket="cs-inbound-emails", Key=key)["Body"].read()
    assert b"O-1001" in body
