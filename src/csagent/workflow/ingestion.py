"""Ingestion point — the SQS-triggered Lambda analogue (I1 production model).

Production shape: SES receipt rule writes the raw message to S3 (content path)
and publishes a lightweight notification — message id + S3 location — through
SNS → SQS (control path). SQS triggers this Lambda in batches; on each delivery
it uses the SES message id as an idempotency key (a conditional DynamoDB write)
before doing any further work, then fetches the object from S3, creates the Case,
and starts the durable workflow. SQS's at-least-once delivery means duplicates
can arrive; the idempotency claim makes processing exactly-once.

This ingestion runs OUTSIDE the durable workflow (deliberately): the durable
execution begins once a Case exists.
"""

from __future__ import annotations

from csagent.deps import Deps
from csagent.models import Case
from csagent.workflow.orchestrator import step_ingest


def ingest_case(key: str, message_id: str, deps: Deps) -> Case | None:
    """Idempotently ingest one inbound email. Claims `message_id`; if newly
    claimed, fetches the S3 object at `key`, parses it, and creates the Case.
    Returns the Case, or None if this message was already processed (duplicate)."""
    if not deps.processed.claim(message_id):
        return None
    try:
        return step_ingest(key, deps)
    except Exception:
        # Ingest failed after claiming the id; release it so an SQS redelivery
        # can retry rather than the email being permanently dropped.
        deps.processed.release(message_id)
        raise


def handle_inbound_notification(detail: dict, deps: Deps) -> Case | None:
    """Handle one control-path notification `{bucket, key, message_id}`: ingest
    idempotently, then (if new) start the durable workflow, which runs to the
    first human-review wait (or straight through to `manual` if the turn
    escalates). Returns the queued/escalated Case, or None on a duplicate
    delivery."""
    from csagent.workflow.durable import start_case_sync

    case = ingest_case(detail["key"], detail["message_id"], deps)
    if case is None:
        return None
    return start_case_sync(case.case_id, deps)
