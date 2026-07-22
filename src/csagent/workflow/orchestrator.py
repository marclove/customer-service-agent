"""Orchestrator: the business logic behind the 5-step case lifecycle (PRD §4)
— ingest, agent turn, queue, [wait for decision], send — as plain functions,
plus the two pipelines that stitch them together for the synchronous/local
execution path: `process_inbound` (ingest through queue-or-escalate) and
`process_decision` (apply a reviewer decision, including the F8 redraft loop).

`csagent.workflow.durable` wraps these same step functions as durable-execution
activities; this module itself has no durable-execution concepts and can be
called directly (e.g. from tests or a non-durable driver).
"""

import json
import time
import uuid

from opentelemetry import context as otel_context

from csagent.agent.session import run_agent_turn
from csagent.config import aws_client
from csagent.deps import Deps
from csagent.egress.sender import archive_outbound, edit_distance, send_reply
from csagent.ingress.parser import parse_email
from csagent.models import AgentResult, Case, ReviewDecision, ReviewItem, now_iso
from csagent.observability.metrics import record_case_metrics
from csagent.observability.tracing import context_from, inject_context, stage_span


def step_ingest(raw_email_key: str, deps: Deps) -> Case:
    """Workflow step 1 (PRD §4): read raw email from S3, parse, create Case."""
    obj = aws_client("s3", deps.cfg).get_object(Bucket=deps.cfg.inbound_bucket, Key=raw_email_key)
    parsed = parse_email(obj["Body"].read())
    case = Case(
        case_id=f"C-{uuid.uuid4().hex[:8]}",
        customer_email=parsed.from_addr,
        subject=parsed.subject,
        raw_email_ref=raw_email_key,
    )
    deps.cases.put(case)
    return case


async def step_agent_turn(case: Case, deps: Deps, message: str | None = None, llm_source=None,
                          judge_fn=None, triage_fn=None) -> AgentResult:
    """Workflow step 2 (PRD §4, F2-F6): run one gamelan turn for this case.
    `message` defaults to the original inbound email body (re-fetched from S3
    via the case's raw email ref); callers pass an explicit `message` for a
    redraft turn (see `redraft_message`). `llm_source`/`judge_fn`/`triage_fn`
    are test-double injection points threaded straight through to
    `run_agent_turn`."""
    if message is None:
        obj = aws_client("s3", deps.cfg).get_object(Bucket=deps.cfg.inbound_bucket, Key=case.raw_email_ref)
        message = parse_email(obj["Body"].read()).body
    return await run_agent_turn(case, message, deps, llm_source=llm_source, judge_fn=judge_fn,
                                triage_fn=triage_fn)


def derive_flags(result: AgentResult) -> list[str]:
    """Flags for reviewer attention: failed guardrail checks plus triage flags."""
    flags = [r.name for r in result.guardrail_report.results if not r.passed]
    if result.triage:
        flags += result.triage.flags
    return flags


def step_queue(case: Case, result: AgentResult, deps: Deps) -> ReviewItem:
    """Workflow step 3 (PRD §4): queue the draft for human review."""
    item = ReviewItem(
        case_id=case.case_id, draft_body=result.draft_body or "",
        citations=result.citations, guardrail_report=result.guardrail_report,
        tool_trace=result.tool_trace, triage=result.triage,
        usage=result.usage,
        flags=derive_flags(result),
        callback_token=uuid.uuid4().hex,
    )
    deps.reviews.put(item)
    deps.cases.set_status(case.case_id, "pending_review")
    aws_client("events", deps.cfg).put_events(Entries=[{
        "EventBusName": deps.cfg.event_bus, "Source": "csagent.workflow",
        "DetailType": "ReviewQueued", "Detail": json.dumps({"case_id": case.case_id}),
    }])
    return item


def step_send(case: Case, item: ReviewItem, deps: Deps) -> str:
    """Workflow step 5 (PRD §4, F9): send the reviewer-approved reply and
    archive it. Sends the edited body when the decision was "edit" (falling
    back to the original draft otherwise), records the normalized edit
    distance between draft and sent body on the ReviewItem, and closes the
    Case. Returns the S3 archive key."""
    body = item.edited_body if (item.decision == "edit" and item.edited_body) else item.draft_body
    message_id = send_reply(case, body, deps.cfg)
    key = archive_outbound(case, body, message_id, deps.cfg)
    item.edit_distance = edit_distance(item.draft_body, body)
    deps.reviews.put(item)
    case.outbound_ref = key
    case.status = "closed"
    case.updated_at = now_iso()
    deps.cases.put(case)
    return key


MAX_TURNS = 3  # 1 initial draft + 2 redrafts (PRD §4)


def redraft_message(item: ReviewItem, notes: str | None) -> str:
    """(F8) Build the synthetic user message for a redraft turn: tells the
    agent the previous draft was rejected and to revise it per the reviewer's
    notes, while keeping the original session's grounding/tone rules. Falls
    back to a placeholder when no notes were given."""
    return (
        "A human reviewer REJECTED your previous draft. Write a fully revised "
        "reply that addresses their notes. Keep every rule from your original "
        "instructions (grounding, citations, tone, no promises).\n\n"
        f"Reviewer notes:\n{notes or '(none provided)'}"
    )


async def process_inbound(raw_email_key: str, deps: Deps, llm_source=None, judge_fn=None,
                          triage_fn=None) -> tuple[Case, AgentResult]:
    """Inbound pipeline: ingest → agent turn → escalate routing (F5) → review queue (F7).
    (F10 wraps this in durable execution.)

    F11: the whole pipeline runs under a root ``case`` span (a no-op unless
    ``tracing.configure()`` was called). The propagation carrier is captured
    right after ingest and stored on the case so ``process_decision`` — which
    runs later, out-of-process from the reviewer's perspective — can resume
    the same trace. A ``queued`` metrics event is always emitted, whether the
    turn escalated straight to manual review or reached the review queue."""
    started = time.monotonic()
    with stage_span("case", raw_email_key):
        with stage_span("ingest", raw_email_key):
            case = step_ingest(raw_email_key, deps)
        case.trace_context = inject_context()
        deps.cases.put(case)
        with stage_span("agent_turn", case.case_id):
            result = await step_agent_turn(case, deps, llm_source=llm_source, judge_fn=judge_fn,
                                           triage_fn=triage_fn)
        if result.outcome == "escalate":
            deps.cases.set_status(case.case_id, "manual")
            record_case_metrics(case.case_id, "queued", cfg=deps.cfg, outcome="escalate",
                                latency_s=round(time.monotonic() - started, 3),
                                flags=result.triage.flags if result.triage else [])
            return case, result
        with stage_span("queue", case.case_id):
            item = step_queue(case, result, deps)
        record_case_metrics(case.case_id, "queued", cfg=deps.cfg, outcome="draft",
                            latency_s=round(time.monotonic() - started, 3),
                            flags=item.flags, needs_attention=result.guardrail_report.needs_attention,
                            turn_count=deps.cases.get(case.case_id).turn_count)
        return case, result


async def process_decision(case_id: str, decision: ReviewDecision, deps: Deps,
                           edited_body: str | None = None, notes: str | None = None,
                           callback_token: str | None = None, **agent_kwargs) -> Case:
    """Decision pipeline (PRD §4 step 5). approve/edit send+archive via
    step_send (F9) and close; reject runs the capped redraft loop (F8) on the
    same session, or routes to manual once MAX_TURNS is reached. F10 turns
    this into the durable-wait callback handler.

    F11: resumes the trace captured on the case at ingest (``process_inbound``)
    so the reviewer's decision — arriving later, via callback — lands as a
    continuation of the same case trace rather than a disconnected one. Emits
    a ``decided`` metrics event for every decision (approve/edit/reject),
    whether it ends in send, redraft, or the MAX_TURNS manual escalation."""
    item = deps.reviews.get(case_id)
    if item is None:
        raise KeyError(case_id)
    if callback_token is not None and callback_token != item.callback_token:
        raise ValueError("callback token mismatch")

    case = deps.cases.get(case_id)
    token_ctx = otel_context.attach(context_from(case.trace_context))
    try:
        with stage_span("decision", case_id):
            deps.reviews.record_decision(case_id, decision, edited_body, notes)
            if decision in ("approve", "edit"):
                item = deps.reviews.get(case_id)           # re-read: decision recorded
                case = deps.cases.get(case_id)
                with stage_span("send", case_id):
                    step_send(case, item, deps)
            elif case.turn_count >= MAX_TURNS:
                deps.cases.set_status(case_id, "manual")
            else:
                deps.cases.set_status(case_id, "redrafting")
                case = deps.cases.get(case_id)
                with stage_span("redraft", case_id):
                    result = await step_agent_turn(case, deps, message=redraft_message(item, notes),
                                                   **agent_kwargs)
                    step_queue(case, result, deps)

        item = deps.reviews.get(case_id)
        record_case_metrics(case_id, "decided", cfg=deps.cfg, decision=decision,
                            edit_distance=item.edit_distance,
                            turn_count=deps.cases.get(case_id).turn_count)
        return deps.cases.get(case_id)
    finally:
        otel_context.detach(token_ctx)
