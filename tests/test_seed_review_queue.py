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
