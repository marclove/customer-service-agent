"""I1 — the review UI resolves the durable workflow's wait_for_callback.

These prove the production-shape flow end to end, offline (scripted LLM + stub
judge/triage): an idempotent ingestion point starts a durable execution that
suspends on a human-review wait; a *separate* review-UI request resolves that
wait via `resume_case` (rebuilding an executor against the case's persistent
store), and the workflow's own `decide` step sends/redrafts. The non-durable
orchestrator path (eval harness / interactive demo) still works unchanged.
"""

import uuid

import pytest
from fastapi.testclient import TestClient

from csagent.deps import Deps
from csagent.ingress.simulator import send_email_fixture
from csagent.models import TriageAnnotation
from csagent.review_ui.app import create_app
from csagent.workflow.durable import set_activity_deps
from csagent.workflow.ingestion import handle_inbound_notification, ingest_case
from tests.support import ScriptedLlmSource, text_part, tool_call_part
from tests.test_agent_turn import StubRetriever, fake_judge

pytestmark = pytest.mark.localstack

PAD = " Grounded padding for the length guardrail, deliberately dull and long."


def legit(subject, body):
    return TriageAnnotation(category="legit", confidence=0.99, language="en")


@pytest.fixture
def ddeps(localstack, tmp_path):
    """Deps isolated to tmp dirs so each case's session log + durable store are
    per-test (no cross-test collisions)."""
    from csagent.stores.fixtures import seed_all

    seed_all(localstack)
    d = Deps.default()
    d.cfg.sessions_dir = str(tmp_path / "sessions")
    d.cfg.durable_dir = str(tmp_path / "durable")
    d.retriever = StubRetriever()
    return d


def _detail(deps, key, message_id=None):
    return {"bucket": deps.cfg.inbound_bucket, "key": key,
            "message_id": message_id or f"<{uuid.uuid4().hex}@test.local>"}


# --------------------------------------------------------------------------- #
# Idempotent ingestion point
# --------------------------------------------------------------------------- #
def test_processed_store_claims_message_once(ddeps):
    mid = f"<{uuid.uuid4().hex}@test.local>"
    assert ddeps.processed.claim(mid) is True      # first delivery: claimed
    assert ddeps.processed.claim(mid) is False     # duplicate: already claimed


def test_ingest_case_dedups_duplicate_delivery(ddeps):
    key = send_email_fixture("fixtures/emails/wismo_shipped.eml", ddeps.cfg)
    mid = f"<{uuid.uuid4().hex}@test.local>"
    case = ingest_case(key, mid, ddeps)
    assert case is not None and case.customer_email == "dana@example.com"
    # Same message id again (SQS at-least-once) -> no duplicate Case created.
    assert ingest_case(key, mid, ddeps) is None


# --------------------------------------------------------------------------- #
# handle_inbound_notification starts a durable case
# --------------------------------------------------------------------------- #
def test_notification_starts_durable_case_to_review_wait(ddeps):
    key = send_email_fixture("fixtures/emails/wismo_shipped.eml", ddeps.cfg)
    llm = ScriptedLlmSource(script=[
        [tool_call_part("c1", "lookup_order", {"order_id": "O-1001"})],
        [text_part("Your table is near Denver [1]." + PAD * 3)],
    ])
    set_activity_deps(ddeps, llm_source=llm, judge_fn=fake_judge, triage_fn=legit)

    case = handle_inbound_notification(_detail(ddeps, key), ddeps)
    assert case is not None
    assert case.status == "pending_review"
    assert case.durable_arn and case.durable_store_dir   # durable execution recorded
    item = ddeps.reviews.get(case.case_id)
    assert item is not None and item.draft_body


def test_notification_duplicate_is_noop(ddeps):
    key = send_email_fixture("fixtures/emails/wismo_shipped.eml", ddeps.cfg)
    mid = f"<{uuid.uuid4().hex}@test.local>"
    llm = ScriptedLlmSource(script=[
        [tool_call_part("c1", "lookup_order", {"order_id": "O-1001"})],
        [text_part("Your table is near Denver [1]." + PAD * 3)],
    ])
    set_activity_deps(ddeps, llm_source=llm, judge_fn=fake_judge, triage_fn=legit)
    first = handle_inbound_notification(_detail(ddeps, key, mid), ddeps)
    assert first is not None
    # Redelivery with the same message id: dropped, no second case/execution.
    assert handle_inbound_notification(_detail(ddeps, key, mid), ddeps) is None


def test_notification_escalate_path_no_review(ddeps):
    key = send_email_fixture("fixtures/emails/injection_ignore.eml", ddeps.cfg)
    set_activity_deps(
        ddeps, llm_source=ScriptedLlmSource(script=[]),
        judge_fn=fake_judge,
        triage_fn=lambda s, b: TriageAnnotation(category="injection", confidence=0.95),
    )
    case = handle_inbound_notification(_detail(ddeps, key), ddeps)
    assert case is not None and case.status == "manual"
    assert ddeps.reviews.get(case.case_id) is None   # escalate never queues a review


# --------------------------------------------------------------------------- #
# The headline I1 proof: the review UI resolves the durable wait.
# --------------------------------------------------------------------------- #
def _post_decision(client, case_id, token, decision, edited_body="", notes=""):
    return client.post(
        f"/case/{case_id}/decision",
        data={"decision": decision, "edited_body": edited_body, "notes": notes,
              "callback_token": token},
        follow_redirects=False,
    )


def test_ui_resolves_durable_wait_approve(ddeps):
    key = send_email_fixture("fixtures/emails/wismo_shipped.eml", ddeps.cfg)
    llm = ScriptedLlmSource(script=[
        [tool_call_part("c1", "lookup_order", {"order_id": "O-1001"})],
        [text_part("Your table is near Denver [1]." + PAD * 3)],
    ])
    set_activity_deps(ddeps, llm_source=llm, judge_fn=fake_judge, triage_fn=legit)
    case = handle_inbound_notification(_detail(ddeps, key), ddeps)
    assert case.status == "pending_review" and case.durable_arn

    client = TestClient(create_app(ddeps))
    item = ddeps.reviews.get(case.case_id)
    resp = _post_decision(client, case.case_id, item.callback_token, "approve")
    assert resp.status_code == 303

    # The UI resolved the durable wait; the workflow's decide step sent+closed.
    closed = ddeps.cases.get(case.case_id)
    assert closed.status == "closed"
    assert closed.outbound_ref
    assert ddeps.reviews.get(case.case_id).decision == "approve"


def test_ui_durable_redraft_then_approve(ddeps):
    key = send_email_fixture("fixtures/emails/wismo_shipped.eml", ddeps.cfg)
    # Initial draft turn (tool_call + draft), then a redraft turn (draft) after
    # the reviewer rejects -- the workflow loops on a second wait_for_callback.
    llm = ScriptedLlmSource(script=[
        [tool_call_part("c1", "lookup_order", {"order_id": "O-1001"})],
        [text_part("Your table is near Denver [1]." + PAD * 3)],
        [text_part("Revised: it left Denver on July 17 [1]." + PAD * 3)],
    ])
    set_activity_deps(ddeps, llm_source=llm, judge_fn=fake_judge, triage_fn=legit)
    case = handle_inbound_notification(_detail(ddeps, key), ddeps)
    assert case.status == "pending_review"

    client = TestClient(create_app(ddeps))

    # Reject via the UI -> the durable workflow redrafts and suspends on the NEXT
    # review wait (this is the F8 x F10 composition the old run_local couldn't drive).
    item1 = ddeps.reviews.get(case.case_id)
    r1 = _post_decision(client, case.case_id, item1.callback_token, "reject",
                        notes="Add the exact scan date.")
    assert r1.status_code == 303
    after_reject = ddeps.cases.get(case.case_id)
    assert after_reject.status == "pending_review"
    assert after_reject.turn_count == 2
    item2 = ddeps.reviews.get(case.case_id)
    assert item2.draft_body.startswith("Revised:")

    # Approve the redraft via the UI -> workflow sends + closes.
    r2 = _post_decision(client, case.case_id, item2.callback_token, "approve")
    assert r2.status_code == 303
    closed = ddeps.cases.get(case.case_id)
    assert closed.status == "closed" and closed.outbound_ref


def _metrics(ddeps):
    import json
    from pathlib import Path

    p = Path(ddeps.cfg.metrics_path)
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text().splitlines() if line.strip()]


def test_durable_path_emits_queued_and_decided_metrics(ddeps, tmp_path):
    """I2: the durable path emits the same lifecycle metrics as the orchestrator
    path — a `queued` event on the draft, a `decided` event on the decision."""
    ddeps.cfg.metrics_path = str(tmp_path / "metrics.jsonl")
    key = send_email_fixture("fixtures/emails/wismo_shipped.eml", ddeps.cfg)
    llm = ScriptedLlmSource(script=[
        [tool_call_part("c1", "lookup_order", {"order_id": "O-1001"})],
        [text_part("Your table is near Denver [1]." + PAD * 3)],
    ])
    set_activity_deps(ddeps, llm_source=llm, judge_fn=fake_judge, triage_fn=legit)
    case = handle_inbound_notification(_detail(ddeps, key), ddeps)

    events = {e["event"]: e for e in _metrics(ddeps) if e["case_id"] == case.case_id}
    assert "queued" in events and events["queued"]["outcome"] == "draft"
    assert events["queued"]["latency_s"] is not None   # ingest->queued wall time

    client = TestClient(create_app(ddeps))
    item = ddeps.reviews.get(case.case_id)
    _post_decision(client, case.case_id, item.callback_token, "approve")
    events = {e["event"]: e for e in _metrics(ddeps) if e["case_id"] == case.case_id}
    assert events["decided"]["decision"] == "approve"


def test_durable_escalate_emits_queued_metric(ddeps, tmp_path):
    ddeps.cfg.metrics_path = str(tmp_path / "metrics.jsonl")
    key = send_email_fixture("fixtures/emails/injection_ignore.eml", ddeps.cfg)
    set_activity_deps(
        ddeps, llm_source=ScriptedLlmSource(script=[]), judge_fn=fake_judge,
        triage_fn=lambda s, b: TriageAnnotation(category="injection", confidence=0.95),
    )
    case = handle_inbound_notification(_detail(ddeps, key), ddeps)
    events = {e["event"]: e for e in _metrics(ddeps) if e["case_id"] == case.case_id}
    assert events["queued"]["outcome"] == "escalate"


def test_durable_path_sets_trace_context(ddeps):
    """I2: start_case establishes the case's trace root, so trace_context (the
    W3C traceparent) is recorded on the Case for the durable path."""
    from csagent.observability import tracing

    tracing.configure(service_name="cs-agent-test")
    try:
        key = send_email_fixture("fixtures/emails/wismo_shipped.eml", ddeps.cfg)
        llm = ScriptedLlmSource(script=[
            [tool_call_part("c1", "lookup_order", {"order_id": "O-1001"})],
            [text_part("Your table is near Denver [1]." + PAD * 3)],
        ])
        set_activity_deps(ddeps, llm_source=llm, judge_fn=fake_judge, triage_fn=legit)
        case = handle_inbound_notification(_detail(ddeps, key), ddeps)
        assert "traceparent" in ddeps.cases.get(case.case_id).trace_context
    finally:
        # Don't leak a real (offline) tracer into the rest of the session.
        tracing._reset_for_tests()


def test_ui_double_submit_is_idempotent(ddeps):
    """A double-submit / browser refresh on an already-decided durable case must
    be a graceful no-op (redirect), not a 500 from resolving a spent callback."""
    key = send_email_fixture("fixtures/emails/wismo_shipped.eml", ddeps.cfg)
    llm = ScriptedLlmSource(script=[
        [tool_call_part("c1", "lookup_order", {"order_id": "O-1001"})],
        [text_part("Your table is near Denver [1]." + PAD * 3)],
    ])
    set_activity_deps(ddeps, llm_source=llm, judge_fn=fake_judge, triage_fn=legit)
    case = handle_inbound_notification(_detail(ddeps, key), ddeps)
    client = TestClient(create_app(ddeps))
    item = ddeps.reviews.get(case.case_id)

    r1 = _post_decision(client, case.case_id, item.callback_token, "approve")
    assert r1.status_code == 303
    assert ddeps.cases.get(case.case_id).status == "closed"
    # Resubmit the same (now stale) form: idempotent, no 500, still closed.
    r2 = _post_decision(client, case.case_id, item.callback_token, "approve")
    assert r2.status_code == 303
    assert ddeps.cases.get(case.case_id).status == "closed"


def test_ingest_case_releases_claim_on_failure(ddeps, monkeypatch):
    """If ingest fails after the message id is claimed, the claim is released so
    an SQS redelivery can retry (the email is not permanently dropped)."""
    import csagent.workflow.ingestion as ingestion_mod

    mid = f"<{uuid.uuid4().hex}@test.local>"

    def boom(key, deps):
        raise RuntimeError("transient S3 failure")

    monkeypatch.setattr(ingestion_mod, "step_ingest", boom)
    with pytest.raises(RuntimeError):
        ingestion_mod.ingest_case("inbound/whatever.eml", mid, ddeps)
    # Claim was released -> a later delivery can claim it again.
    assert ddeps.processed.claim(mid) is True


def test_ui_nondurable_case_still_uses_process_decision(ddeps):
    """Backward-compat: a case created via the non-durable orchestrator path has
    no durable_arn, so the UI resolves it through process_decision as before."""
    import asyncio

    from csagent.workflow.orchestrator import process_inbound

    key = send_email_fixture("fixtures/emails/wismo_shipped.eml", ddeps.cfg)
    llm = ScriptedLlmSource(script=[
        [tool_call_part("c1", "lookup_order", {"order_id": "O-1001"})],
        [text_part("Your table is near Denver [1]." + PAD * 3)],
    ])
    case, _ = asyncio.run(process_inbound(key, ddeps, llm_source=llm,
                                          judge_fn=fake_judge, triage_fn=legit))
    assert case.durable_arn is None                  # non-durable path

    client = TestClient(create_app(ddeps))
    item = ddeps.reviews.get(case.case_id)
    resp = _post_decision(client, case.case_id, item.callback_token, "approve")
    assert resp.status_code == 303
    assert ddeps.cases.get(case.case_id).status == "closed"
