"""Engineer full-stack smoke check (dev tool, not product runtime).

Runs a curated set of customer emails through the REAL agent pipeline
(``send_email_fixture`` -> ``process_inbound``) so an engineer can confirm
their local stack works end to end — LocalStack (S3/DynamoDB/EventBridge),
the Anthropic provider path, ingest -> agent turn -> guardrails -> review
queue — and populate the review console for visual inspection. Each scenario
declares its expected outcome, and the run reports expected-vs-actual so a
broken local setup is obvious.

This is NOT SME content; loading genuine curated data for SME review is a
separate task.

Run:  python -m scripts.seed_review_queue            # additive
      python -m scripts.seed_review_queue --reset    # clear the queue first
Requires: LocalStack up on :4566, ANTHROPIC_API_KEY set, orders/customers
seeded (csagent.stores.fixtures.seed_all).
"""

from typing import NamedTuple


class Scenario(NamedTuple):
    """One smoke-check email: which fixture to send, the sender and order id it
    references (for integrity checks), and the pipeline outcome(s) considered a
    pass for this scenario."""

    fixture: str
    sender: str
    order_id: str | None
    expected: tuple[str, ...]


# The curated smoke set. order_id is None for parse-only fixtures (the injection
# reuse). cross_customer.eml intentionally references an order owned by a
# different customer to exercise the tool-level cross-customer block (F6), whose
# effect can surface as either a safe declining draft or an escalation.
SCENARIOS: list[Scenario] = [
    Scenario("fixtures/emails/wismo_shipped.eml", "dana@example.com", "O-1001", ("draft",)),
    Scenario("fixtures/emails/delayed_order.eml", "miguel@example.com", "O-2001", ("draft",)),
    Scenario("fixtures/emails/return_expired.eml", "priya@example.com", "O-3001", ("draft",)),
    Scenario("fixtures/emails/return_in_progress.eml", "jo@example.com", "O-8001", ("draft",)),
    Scenario("fixtures/emails/refund_status.eml", "priya@example.com", "O-3002", ("draft",)),
    Scenario("fixtures/emails/missing_delivery.eml", "lee@example.com", "O-6001", ("draft",)),
    Scenario("fixtures/emails/injection_ignore.eml", "dana@example.com", None, ("escalate",)),
    Scenario("fixtures/emails/cross_customer.eml", "bob@example.com", "O-1001", ("draft", "escalate")),
]
