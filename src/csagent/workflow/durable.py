"""F10 + I1 — Durable execution around the agent pipeline, with a review UI that
resolves the human-review wait across a process boundary.

Production shape (per the I1 design): an SQS-triggered ingestion Lambda ingests
the email OUTSIDE the durable workflow (idempotency-keyed on the SES message id)
and then starts a durable execution. The durable workflow runs the agent turn,
queues the draft, and suspends on a durable ``wait_for_callback`` for human
review. A separate process (the review UI) resolves that wait via
``send_callback_success`` — the analogue of the Step Functions ``SendTaskSuccess``
call a console/API would make.

Locally the AWS durable-execution *testing* SDK is fully **synchronous** (verified
in ``docs/superpowers/plans/notes-durable-sdk.md``). To bridge a separate UI
process to a suspended execution we use a **persistent** ``FileSystemExecutionStore``
per case (``{cfg.durable_dir}/{case_id}``): ``start_case`` drives the workflow to
its first suspend and tears its stack down (state persists on disk), and
``resume_case`` rebuilds a fresh stack against the same store to resolve the
callback and drive forward — the exact cross-process mechanism proven by the F10
crash-recovery test.

Design rules (unchanged from F10):
- Activities are thin wrappers over the existing (async) orchestrator functions;
  they do NOT reimplement pipeline logic. Async is bridged with ``asyncio.run``
  (safe: step bodies run on the scheduler worker thread, not a live event loop).
- ``AgentResult`` crosses step boundaries as ``.model_dump(mode="json")``.
- ``Deps`` and injectable test doubles ride a module-level registry.
"""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import contextmanager

from opentelemetry import context as otel_context

from aws_durable_execution_sdk_python import (
    DurableContext,
    StepContext,
    durable_execution,
    durable_step,
)
from aws_durable_execution_sdk_python.execution import InvocationStatus
from aws_durable_execution_sdk_python_testing.checkpoint.processor import (
    CheckpointProcessor,
)
from aws_durable_execution_sdk_python_testing.client import InMemoryServiceClient
from aws_durable_execution_sdk_python_testing.executor import (
    Executor,
    StartDurableExecutionInput,
)
from aws_durable_execution_sdk_python_testing.invoker import InProcessInvoker
from aws_durable_execution_sdk_python_testing.runner import (
    _get_callback_id_from_events,
)
from aws_durable_execution_sdk_python_testing.scheduler import Scheduler
from aws_durable_execution_sdk_python_testing.stores.filesystem import (
    FileSystemExecutionStore,
)

from csagent.deps import Deps
from csagent.models import AgentResult, Case
from csagent.observability.metrics import record_case_metrics
from csagent.observability.tracing import context_from, inject_context, stage_span
from csagent.workflow.orchestrator import (
    MAX_TURNS,
    process_decision,
    step_agent_turn,
    step_ingest,
    step_queue,
)


def _latency_since(iso_ts: str) -> float | None:
    """Wall-clock seconds from an ISO-8601 timestamp to now (ingest->queued
    latency for the durable path's `queued` metric). None if unparseable."""
    from datetime import datetime, timezone

    try:
        t0 = datetime.fromisoformat(iso_ts)
        return round((datetime.now(timezone.utc) - t0).total_seconds(), 3)
    except (ValueError, TypeError):
        return None


@contextmanager
def _traced_step(deps: Deps, case_id: str, span_name: str):
    """Run a durable step (agent_turn/escalate/queue) under the case's
    propagated trace context and a child stage span — one leg of the I2
    one-trace-per-case story (`process_decision` resumes the same
    trace_context separately for the decision/send/redraft spans; ingest runs
    outside the durable workflow entirely). All no-ops when tracing is
    unconfigured (stage_span yields None, context is the current one)."""
    case = deps.cases.get(case_id)
    tc = case.trace_context if case is not None else {}
    token = otel_context.attach(context_from(tc))
    try:
        with stage_span(span_name, case_id):
            yield
    finally:
        otel_context.detach(token)

# --------------------------------------------------------------------------- #
# Activity dependency registry
#
# Deps + injectable test doubles (llm_source / judge_fn / triage_fn) cannot be
# JSON-serialized through the durable history, so activities read them from this
# module-level registry, set before the workflow executes.
# --------------------------------------------------------------------------- #
_DEPS: Deps | None = None
_AGENT_KWARGS: dict = {}


def set_activity_deps(deps: Deps, **agent_kwargs) -> None:
    """Bind the Deps and agent test-doubles the durable activities will use."""
    global _DEPS, _AGENT_KWARGS
    _DEPS = deps
    _AGENT_KWARGS = agent_kwargs


def _deps() -> Deps:
    """Fetch the Deps bound by `set_activity_deps`; raises if an activity runs
    before the registry is populated (e.g. workflow started without setup)."""
    if _DEPS is None:
        raise RuntimeError("Activity deps not set; call set_activity_deps() first.")
    return _DEPS


# Name passed to context.wait_for_callback. History lookups use name=None
# ("latest active callback"), which correctly handles the redraft loop's repeated
# same-named waits — passing the name returns the FIRST match and raises once it
# has completed.
CALLBACK_NAME = "await_reviewer_decision"


# --------------------------------------------------------------------------- #
# Activities — thin wrappers over the orchestrator functions. Each is a plain
# `def` (durable steps are synchronous); async functions are bridged with
# asyncio.run(...). Ingest is NOT a durable step: it runs in the ingestion point
# (csagent.workflow.ingestion) before the durable execution starts.
# --------------------------------------------------------------------------- #
@durable_step
def agent_turn_activity(step_ctx: StepContext, case_id: str) -> dict:
    """PRD §4 step 2: run one agent turn. Returns AgentResult as a JSON dict."""
    deps = _deps()
    with _traced_step(deps, case_id, "agent_turn"):
        case = deps.cases.get(case_id)
        result = asyncio.run(step_agent_turn(case, deps, **_AGENT_KWARGS))
        return result.model_dump(mode="json")


@durable_step
def mark_manual_activity(step_ctx: StepContext, case_id: str, result_dict: dict) -> str:
    """Escalation branch of PRD §4 step 2 (F5): route a triage hard-fail to
    manual review with no draft. Emits the escalate 'queued' metric so the
    durable path records the same lifecycle metrics as the orchestrator path
    (I2). Returns status."""
    deps = _deps()
    with _traced_step(deps, case_id, "escalate"):
        deps.cases.set_status(case_id, "manual")
        triage = (result_dict.get("triage") or {})
        case = deps.cases.get(case_id)
        record_case_metrics(case_id, "queued", cfg=deps.cfg, outcome="escalate",
                            latency_s=_latency_since(case.created_at) if case else None,
                            flags=triage.get("flags", []))
        return "manual"


@durable_step
def queue_activity(step_ctx: StepContext, case_id: str, result_dict: dict) -> str:
    """PRD §4 step 3: queue the first draft for human review (F7). Emits the
    draft 'queued' metric (I2). The durable SDK runs this step body exactly once
    (skipped on replay), so the metric is written exactly once."""
    deps = _deps()
    with _traced_step(deps, case_id, "queue"):
        case = deps.cases.get(case_id)
        result = AgentResult.model_validate(result_dict)
        item = step_queue(case, result, deps)
        record_case_metrics(case_id, "queued", cfg=deps.cfg, outcome="draft",
                            latency_s=_latency_since(case.created_at),
                            flags=item.flags,
                            needs_attention=result.guardrail_report.needs_attention,
                            turn_count=deps.cases.get(case_id).turn_count)
        return item.case_id


@durable_step
def decide_activity(step_ctx: StepContext, case_id: str, decision: dict) -> str:
    """PRD §4 step 5: apply the reviewer decision via `process_decision`.

    approve/edit -> send + archive + close (F9); reject -> capped redraft loop
    (F8) which re-queues a fresh ReviewItem, or routes to manual at MAX_TURNS.
    Returns the resulting case status so the workflow can decide whether to loop.
    """
    deps = _deps()
    case = asyncio.run(
        process_decision(
            case_id,
            decision["decision"],
            deps,
            edited_body=decision.get("edited_body"),
            notes=decision.get("notes"),
            **_AGENT_KWARGS,
        )
    )
    return case.status


# --------------------------------------------------------------------------- #
# The durable workflow (PRD §4 steps 2–5; ingest happens outside — see module
# docstring). `event` is a JSON string carrying the already-ingested case_id.
# --------------------------------------------------------------------------- #
@durable_execution
def handle_email_workflow(event, context: DurableContext) -> str:
    """Durable per-case workflow: agent turn -> escalate-or-queue ->
    wait-for-callback -> decide, with a bounded redraft loop. Returns case_id."""
    payload = json.loads(event) if isinstance(event, str) else event
    case_id = payload["case_id"]

    result_dict = context.step(agent_turn_activity(case_id), name="step_agent_turn")

    if result_dict["outcome"] == "escalate":
        context.step(mark_manual_activity(case_id, result_dict), name="mark_manual")
        return case_id

    # First draft queued for review (F7). Redrafts are re-queued inside
    # process_decision (decide_activity), so we only queue the initial draft here.
    context.step(queue_activity(case_id, result_dict), name="step_queue")

    # Human-review gate: one wait_for_callback per queued draft. The submitter
    # binds the SDK-minted callback_id onto the pending ReviewItem (display/audit);
    # resolution polls history for the latest active callback, so the review UI /
    # local driver can resolve each wait — including successive redraft waits.
    for _ in range(MAX_TURNS + 1):
        raw_decision = context.wait_for_callback(
            lambda callback_id, wctx: _bind_callback(case_id, callback_id),
            name=CALLBACK_NAME,
        )
        decision = json.loads(raw_decision) if isinstance(raw_decision, str) else raw_decision
        status = context.step(decide_activity(case_id, decision), name="step_decide")
        if status in ("closed", "manual"):
            return case_id
        # status == "redrafting": process_decision re-queued a fresh ReviewItem;
        # loop back to wait on the next reviewer decision.

    return case_id


def _bind_callback(case_id: str, callback_id: str) -> None:
    """wait_for_callback submitter: record the SDK-minted callback_id on the
    pending ReviewItem (for audit/display). Runs inside the checkpointed submitter
    step on the scheduler worker thread."""
    deps = _deps()
    item = deps.reviews.get(case_id)
    if item is not None:
        item.callback_token = callback_id
        deps.reviews.put(item)


# --------------------------------------------------------------------------- #
# Low-level durable stack (per notes-durable-sdk.md §5). A fresh stack against a
# persistent store can resolve a callback created by an earlier stack and drive
# the workflow forward — the cross-process bridge start_case/resume_case rely on.
# --------------------------------------------------------------------------- #
def _build_stack(store):
    """Assemble one in-process durable-execution stack (scheduler, checkpoint
    processor, in-memory service client, invoker, executor) wired to `store`,
    per the testing SDK's setup in notes-durable-sdk.md §5. Building a fresh
    stack against the same persistent `store` is how a separate process (or
    `resume_case_sync`) picks up an execution suspended by an earlier stack."""
    scheduler = Scheduler()
    scheduler.start()
    checkpoint_processor = CheckpointProcessor(store=store, scheduler=scheduler)
    service_client = InMemoryServiceClient(checkpoint_processor)
    invoker = InProcessInvoker(handle_email_workflow, service_client)
    executor = Executor(
        store=store, scheduler=scheduler, invoker=invoker,
        checkpoint_processor=checkpoint_processor,
    )
    checkpoint_processor.add_execution_observer(executor)
    return scheduler, executor


def _start_input(case_id: str, payload: str) -> StartDurableExecutionInput:
    """Build the testing SDK's execution-start request for one case: fixed
    placeholder account/tenant/function identifiers (this POC never talks to
    real Lambda) plus a per-case execution name and the JSON `payload`."""
    return StartDurableExecutionInput(
        account_id="123456789012", function_name="cs-agent-workflow",
        function_qualifier="$LATEST", execution_name=f"case-{case_id}",
        execution_timeout_seconds=60, execution_retention_period_days=7,
        invocation_id=None, trace_fields={}, tenant_id="tenant-001", input=payload,
    )


def _safe_load(store, arn, retries: int = 50):
    """Load the persisted Execution, tolerating the FileSystemExecutionStore's
    non-atomic write (a poll can read a partial file mid-write)."""
    last_exc = None
    for _ in range(retries):
        try:
            return store.load(arn)
        except (ValueError, OSError) as exc:  # JSONDecodeError is a ValueError
            last_exc = exc
            time.sleep(0.02)
    raise last_exc


def _latest_active_callback(executor, arn) -> str | None:
    """The id of the latest not-yet-resolved reviewer callback, or None."""
    try:
        history = executor.get_execution_history(arn)
    except Exception:
        return None
    return _get_callback_id_from_events(history.events, name=None)


def _store_dir(deps: Deps, case_id: str) -> str:
    """Filesystem path for this case's persistent FileSystemExecutionStore
    (`{cfg.durable_dir}/{case_id}`), creating the parent directory if needed."""
    from pathlib import Path

    d = Path(deps.cfg.durable_dir) / case_id
    d.parent.mkdir(parents=True, exist_ok=True)
    return str(d)


# --------------------------------------------------------------------------- #
# Production-shape primitives: start a durable case (run to first review wait)
# and resume it with a reviewer decision (run to next wait or completion). Both
# are synchronous (the SDK is); callers on an event loop use asyncio.to_thread.
# --------------------------------------------------------------------------- #
def start_case_sync(case_id: str, deps: Deps, timeout: float = 30.0) -> Case:
    """Start the durable workflow for an already-ingested case and drive it to
    the first review wait (or to completion on escalate). Records the execution
    ARN + store dir on the Case so a later process (the UI) can resume it, then
    tears down this process's stack — the suspend state persists on disk."""
    store_dir = _store_dir(deps, case_id)
    store = FileSystemExecutionStore.create(store_dir)
    scheduler, executor = _build_stack(store)
    # Establish the case's trace root here (I2): capture the context inside a
    # `case` span so the durable activities (agent_turn/queue on worker threads)
    # and the later decision side all link into one trace per case. No-op when
    # tracing is unconfigured.
    with stage_span("case", case_id):
        case = deps.cases.get(case_id)
        if case is not None:
            case.trace_context = inject_context()
            deps.cases.put(case)
        try:
            payload = json.dumps({"case_id": case_id})
            arn = executor.start_execution(_start_input(case_id, payload)).execution_arn
            deadline = time.time() + timeout
            while time.time() < deadline:
                if _safe_load(store, arn).is_complete:
                    break
                if _latest_active_callback(executor, arn) is not None:
                    break  # suspended at the first review wait
                time.sleep(0.02)
        finally:
            scheduler.stop()

    case = deps.cases.get(case_id)
    if case is None:
        raise RuntimeError(f"start_case: case {case_id} not found after execution")
    case.durable_arn = arn
    case.durable_store_dir = store_dir
    from csagent.models import now_iso

    case.updated_at = now_iso()
    deps.cases.put(case)
    return case


def resume_case_sync(case_id: str, decision: dict, deps: Deps, timeout: float = 30.0) -> Case:
    """Resume a suspended durable case with a reviewer decision. Rebuilds a fresh
    stack against the case's persistent store (as a separate process would),
    resolves the current review callback, and drives forward until the workflow
    completes (approve/edit/cap -> closed/manual) or suspends at the next review
    wait (redraft). Returns the updated Case."""
    case = deps.cases.get(case_id)
    if case is None or not case.durable_arn or not case.durable_store_dir:
        raise ValueError(f"case {case_id} is not a resumable durable execution")
    arn = case.durable_arn
    store = FileSystemExecutionStore.create(case.durable_store_dir)
    scheduler, executor = _build_stack(store)
    try:
        callback_id = _latest_active_callback(executor, arn)
        if callback_id is None:
            # No pending callback: the case was already decided (e.g. a
            # double-submit / browser refresh). Idempotent no-op.
            return case
        executor.send_callback_success(callback_id, result=json.dumps(decision).encode())
        # Drive forward: done, or a NEW review callback (redraft) appears.
        deadline = time.time() + timeout
        while time.time() < deadline:
            if _safe_load(store, arn).is_complete:
                break
            nxt = _latest_active_callback(executor, arn)
            if nxt is not None and nxt != callback_id:
                break  # redraft: suspended on the next review wait
            time.sleep(0.02)
    finally:
        scheduler.stop()

    updated = deps.cases.get(case_id)
    if updated is None:
        raise RuntimeError(f"resume_case: case {case_id} vanished")
    return updated


async def start_case(case_id: str, deps: Deps) -> Case:
    """Async wrapper over start_case_sync (drives the blocking runner off-loop)."""
    return await asyncio.to_thread(start_case_sync, case_id, deps)


async def resume_case(case_id: str, decision: dict, deps: Deps) -> Case:
    """Async wrapper over resume_case_sync (drives the blocking runner off-loop)."""
    return await asyncio.to_thread(resume_case_sync, case_id, decision, deps)


# --------------------------------------------------------------------------- #
# Local test/demo driver — ingests, then drives start_case + resume_case in one
# process, answering each review wait via `decision_provider`. This is the same
# pair of primitives the UI uses; here a synchronous provider stands in for the
# human so the flow can run end-to-end in a test.
# --------------------------------------------------------------------------- #
async def run_local(raw_email_key: str, deps: Deps, decision_provider, **agent_kwargs) -> Case:
    """Ingest `raw_email_key`, run the durable workflow to completion, answering
    each human-review wait with `decision_provider(item_dict) -> {"decision":...}`.
    Test doubles may be bound here as agent_kwargs or via set_activity_deps()."""
    global _DEPS, _AGENT_KWARGS
    _DEPS = deps
    if agent_kwargs:
        _AGENT_KWARGS = agent_kwargs
    case = step_ingest(raw_email_key, deps)  # ingest outside the durable workflow
    return await asyncio.to_thread(_run_local_sync, case.case_id, deps, decision_provider)


def _run_local_sync(case_id: str, deps: Deps, decision_provider) -> Case:
    """Blocking driver behind `run_local`: starts the case, then repeatedly
    fetches the pending ReviewItem, asks `decision_provider` for a decision,
    and resumes the execution, for as long as the case sits in
    `pending_review`/`redrafting` (bounded by the redraft cap). Raises if the
    workflow exits the loop without reaching a terminal (closed/manual)
    status — a bug in the driver or the workflow, not an expected outcome."""
    case = start_case_sync(case_id, deps)
    guard = 0
    while case.status in ("pending_review", "redrafting") and guard <= MAX_TURNS + 1:
        item = deps.reviews.get(case_id)
        decision = decision_provider(item.model_dump(mode="json"))
        case = resume_case_sync(case_id, decision, deps)
        guard += 1
    if case.status not in ("closed", "manual"):
        raise RuntimeError(f"workflow did not reach a terminal state: {case.status}")
    return case


# Retained for callers/tests that introspect the InvocationStatus success value.
__all__ = [
    "handle_email_workflow", "set_activity_deps",
    "start_case", "start_case_sync", "resume_case", "resume_case_sync",
    "run_local", "InvocationStatus", "CALLBACK_NAME",
]
