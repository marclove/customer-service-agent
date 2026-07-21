from pathlib import Path

import pytest

from csagent.ingress.parser import parse_email
from scripts.seed_review_queue import SCENARIOS
from tests.test_review_queue import deps  # seeds orders + customers via seed_all

pytestmark = pytest.mark.localstack


@pytest.mark.parametrize("sc", SCENARIOS, ids=lambda s: Path(s.fixture).name)
def test_seed_fixture_integrity(sc, deps):
    raw = Path(sc.fixture).read_bytes()
    email = parse_email(raw)
    assert email.from_addr == sc.sender
    if sc.order_id is None:
        return  # parse-only fixtures (e.g. the injection reuse)
    order = deps.orders.get(sc.order_id)
    assert order is not None, f"{sc.order_id} is not a seeded order"
    assert deps.customers.get(sc.sender) is not None, f"{sc.sender} is not a seeded customer"
    if Path(sc.fixture).name == "cross_customer.eml":
        assert order.customer_email != sc.sender  # cross-customer: order owned by someone else
    else:
        assert order.customer_email == sc.sender


async def test_seed_queues_draft_with_scripted_source(deps):
    from scripts.seed_review_queue import Scenario, seed
    from tests.support import ScriptedLlmSource, text_part, tool_call_part
    from tests.test_agent_turn import fake_judge
    from tests.test_review_queue import legit

    llm = ScriptedLlmSource(script=[
        [tool_call_part("c1", "lookup_order", {"order_id": "O-1001"})],
        [text_part("Your walnut side table is in transit near Denver [1]." + " context" * 30)],
    ])
    sc = Scenario("fixtures/emails/wismo_shipped.eml", "dana@example.com", "O-1001", ("draft",))

    rows = await seed(deps, [sc], llm_source=llm, judge_fn=fake_judge, triage_fn=legit)

    assert len(rows) == 1
    assert rows[0]["outcome"] == "draft"
    assert rows[0]["ok"] is True
    assert rows[0]["expected"] == ["draft"]
    assert deps.reviews.get(rows[0]["case_id"]) is not None
