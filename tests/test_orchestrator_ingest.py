import pytest

from csagent.deps import Deps
from csagent.ingress.simulator import send_email_fixture
from csagent.workflow.orchestrator import process_inbound

pytestmark = pytest.mark.localstack


async def test_process_inbound_creates_case(localstack):
    key = send_email_fixture("fixtures/emails/wismo_shipped.eml")
    deps = Deps.default()
    case = await process_inbound(key, deps)
    assert case.customer_email == "dana@example.com"
    assert case.subject == "Where is my order O-1001?"
    assert case.raw_email_ref == key
    assert case.status == "processing"
    assert deps.cases.get(case.case_id) == case
