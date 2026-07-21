import pytest

from csagent.stores.dynamo import CustomerStore, OrderStore
from csagent.stores.fixtures import seed_all

pytestmark = pytest.mark.localstack


@pytest.fixture(scope="module")
def seeded(localstack):
    seed_all(localstack)
    return localstack


def test_customer_lookup(seeded):
    dana = CustomerStore().get("dana@example.com")
    assert dana is not None and dana.name == "Dana Whitfield"


def test_unknown_customer_is_none(seeded):
    assert CustomerStore().get("stranger@example.com") is None


def test_order_lookup_and_listing(seeded):
    order = OrderStore().get("O-1001")
    assert order.status == "shipped" and order.customer_email == "dana@example.com"
    mine = OrderStore().list_for_customer("dana@example.com")
    assert {o.order_id for o in mine} == {"O-1001", "O-1002"}
