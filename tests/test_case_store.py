import uuid

import pytest

from csagent.models import Case
from csagent.stores.dynamo import CaseStore

pytestmark = pytest.mark.localstack


def make_case() -> Case:
    return Case(
        case_id=f"C-{uuid.uuid4().hex[:8]}",
        customer_email="dana@example.com",
        subject="Where is my order O-1001?",
        raw_email_ref="inbound/test.eml",
    )


def test_put_get_roundtrip(localstack):
    store = CaseStore()
    case = make_case()
    store.put(case)
    got = store.get(case.case_id)
    assert got == case


def test_get_missing_returns_none(localstack):
    assert CaseStore().get("C-nope") is None


def test_set_status_and_increment_turn(localstack):
    store = CaseStore()
    case = make_case()
    store.put(case)
    store.set_status(case.case_id, "manual")
    assert store.get(case.case_id).status == "manual"
    assert store.increment_turn(case.case_id) == 1
    assert store.increment_turn(case.case_id) == 2
    assert store.get(case.case_id).turn_count == 2
