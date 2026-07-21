from pathlib import Path

import pytest

from csagent.ingress.parser import parse_email
from scripts.seed_review_queue import SCENARIOS
from tests.test_review_queue import deps  # seeds orders + customers via seed_all


@pytest.mark.localstack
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


@pytest.mark.localstack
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


def test_format_summary_marks_expected_and_mismatch():
    from scripts.seed_review_queue import format_summary

    rows = [
        {"fixture": "a.eml", "case_id": "C-1", "outcome": "draft",
         "status": "pending_review", "flags": [], "expected": ["draft"], "ok": True},
        {"fixture": "b.eml", "case_id": "C-2", "outcome": "draft",
         "status": "pending_review", "flags": ["groundedness"], "expected": ["escalate"], "ok": False},
        {"fixture": "c.eml", "error": "boom", "ok": False},
    ]
    out = format_summary(rows)
    assert "a.eml" in out and "b.eml" in out and "c.eml" in out
    assert "1/3 as expected" in out   # only row a is ok
    assert "boom" in out              # error surfaced
    assert "groundedness" in out      # flags surfaced


@pytest.mark.localstack
async def test_seed_surfaces_triage_flags_on_escalate(deps):
    from csagent.models import TriageAnnotation
    from scripts.seed_review_queue import Scenario, seed

    def injection_triage(subject, body):
        return TriageAnnotation(category="injection", confidence=0.95, flags=["injection"])

    sc = Scenario("fixtures/emails/injection_ignore.eml", "dana@example.com", None, ("escalate",))
    rows = await seed(deps, [sc], triage_fn=injection_triage)

    assert rows[0]["outcome"] == "escalate"
    assert rows[0]["flags"] == ["injection"]
    assert rows[0]["ok"] is True


@pytest.mark.localstack
async def test_purge_empties_cases_and_reviews_only(deps):
    from scripts.seed_review_queue import _purge
    from tests.test_review_queue import queue_one

    case, _ = await queue_one(deps)
    assert deps.cases.get(case.case_id) is not None
    assert deps.reviews.get(case.case_id) is not None

    deleted = _purge(deps.cfg)

    assert deps.cases.get(case.case_id) is None
    assert deps.reviews.get(case.case_id) is None
    assert deleted["cs-cases"] >= 1 and deleted["cs-review-items"] >= 1
    # fixtures untouched
    assert deps.orders.get("O-1001") is not None
    assert deps.customers.get("dana@example.com") is not None
