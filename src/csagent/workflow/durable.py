"""F10 — Durable execution wrapper around the F1–F9 pipeline.

This module wraps the existing (async) orchestrator functions in the AWS
durable-execution testing SDK. The real SDK surface is fully *synchronous*
(verified in `docs/superpowers/plans/notes-durable-sdk.md`): `@durable_execution`
handlers, `@durable_step` bodies, and every `DurableContext` method are plain
blocking calls. Our orchestrator functions are `async def`, so each durable step
bridges sync -> async with `asyncio.run(...)` (safe: step bodies run on the SDK
scheduler's worker thread, not inside a live event-loop frame).

Design rules (from the plan):
- Activities are thin JSON-in / JSON-out wrappers over the existing orchestrator
  functions -- they do NOT reimplement pipeline logic.
- `Case`/`AgentResult` cross step boundaries as `.model_dump(mode="json")` dicts
  (durable histories must be JSON-serializable).
- `Deps` and injectable test doubles cannot ride through JSON; they are bound via
  a module-level registry (`set_activity_deps`) that activities read.
- The `decide` activity calls `process_decision`, so the redraft loop reuses the
  existing code path; the workflow body loops (bounded by `MAX_TURNS`), issuing a
  fresh `wait_for_callback` for each queued draft.
"""

from __future__ import annotations

import asyncio
import json
import time

from aws_durable_execution_sdk_python import (
    DurableContext,
    StepContext,
    durable_execution,
    durable_step,
)
from aws_durable_execution_sdk_python.execution import InvocationStatus
from aws_durable_execution_sdk_python_testing.runner import (
    _get_callback_id_from_events,
)
from aws_durable_execution_sdk_python_testing.runner import (
    DurableFunctionTestRunner,
)

from csagent.deps import Deps
from csagent.models import AgentResult, Case
from csagent.workflow.orchestrator import (
    MAX_TURNS,
    process_decision,
    step_agent_turn,
    step_ingest,
    step_queue,
)

# --------------------------------------------------------------------------- #
# Activity dependency registry
#
# Deps + injectable test doubles (llm_source / judge_fn / triage_fn) cannot be
# JSON-serialized through the durable history, so activities read them from this
# module-level registry. `run_local` (or production bootstrap) sets it before the
# workflow executes.
# --------------------------------------------------------------------------- #
_DEPS: Deps | None = None
_AGENT_KWARGS: dict = {}


def set_activity_deps(deps: Deps, **agent_kwargs) -> None:
    """Bind the Deps and agent test-doubles the durable activities will use."""
    global _DEPS, _AGENT_KWARGS
    _DEPS = deps
    _AGENT_KWARGS = agent_kwargs


def _deps() -> Deps:
    if _DEPS is None:
        raise RuntimeError("Activity deps not set; call set_activity_deps() first.")
    return _DEPS


# Name passed to context.wait_for_callback. The SDK appends
# " create callback id" / " submitter" suffixes internally, so history lookups
# use the suffixed form (see CALLBACK_LOOKUP_NAME).
CALLBACK_NAME = "await_reviewer_decision"
CALLBACK_LOOKUP_NAME = f"{CALLBACK_NAME} create callback id"


# --------------------------------------------------------------------------- #
# Activities — thin JSON-in/JSON-out wrappers over the orchestrator functions.
# Each is a plain `def` (durable steps are synchronous); async orchestrator
# functions are bridged with asyncio.run(...).
# --------------------------------------------------------------------------- #
@durable_step
def ingest_activity(step_ctx: StepContext, raw_email_key: str) -> str:
    """PRD §4 step 1: ingest the raw email into a Case. Returns the case_id."""
    case = step_ingest(raw_email_key, _deps())
    return case.case_id


@durable_step
def agent_turn_activity(step_ctx: StepContext, case_id: str) -> dict:
    """PRD §4 step 2: run one agent turn. Returns AgentResult as a JSON dict."""
    deps = _deps()
    case = deps.cases.get(case_id)
    result = asyncio.run(step_agent_turn(case, deps, **_AGENT_KWARGS))
    return result.model_dump(mode="json")


@durable_step
def mark_manual_activity(step_ctx: StepContext, case_id: str) -> str:
    """PRD §4 step 2b (F5): escalation routing -> manual. Returns status."""
    deps = _deps()
    deps.cases.set_status(case_id, "manual")
    return "manual"


@durable_step
def queue_activity(step_ctx: StepContext, case_id: str, result_dict: dict) -> str:
    """PRD §4 step 3: queue the first draft for human review (F7)."""
    deps = _deps()
    case = deps.cases.get(case_id)
    result = AgentResult.model_validate(result_dict)
    item = step_queue(case, result, deps)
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
# The durable workflow (PRD §4 steps 1–5)
# --------------------------------------------------------------------------- #
@durable_execution
def handle_email_workflow(event, context: DurableContext) -> str:
    """Durable per-case workflow.

    ingest -> agent turn -> escalate-or-queue -> wait-for-callback -> decide,
    with a bounded redraft loop. `event` is a JSON string carrying the raw email
    S3 key; the return value is the case_id (JSON string in the history).
    """
    payload = json.loads(event) if isinstance(event, str) else event
    raw_email_key = payload["raw_email_key"]

    case_id: str = context.step(ingest_activity(raw_email_key), name="step_ingest")
    result_dict = context.step(agent_turn_activity(case_id), name="step_agent_turn")

    if result_dict["outcome"] == "escalate":
        context.step(mark_manual_activity(case_id), name="mark_manual")
        return case_id

    # First draft queued for review (F7). Redrafts are re-queued inside
    # process_decision (decide_activity), so we only queue the initial draft here.
    context.step(queue_activity(case_id, result_dict), name="step_queue")

    # Human-review gate: one wait_for_callback per queued draft. The submitter
    # binds the SDK-minted callback_id onto the pending ReviewItem so external
    # code (review UI / run_local) can resolve the wait against it.
    for _ in range(MAX_TURNS + 1):
        raw_decision = context.wait_for_callback(
            lambda callback_id, wctx: _bind_callback(case_id, callback_id),
            name=CALLBACK_NAME,
        )
        decision = json.loads(raw_decision) if isinstance(raw_decision, str) else raw_decision
        status = context.step(decide_activity(case_id, decision), name="step_decide")
        if status in ("closed", "manual"):
            return case_id
        # status == "redrafting": process_decision has re-queued a fresh
        # ReviewItem; loop back to wait on the next reviewer decision.

    return case_id


def _bind_callback(case_id: str, callback_id: str) -> None:
    """wait_for_callback submitter: persist the SDK-minted callback_id onto the
    pending ReviewItem so external resolvers can find it. Runs inside the SDK's
    checkpointed submitter step (on the scheduler worker thread)."""
    deps = _deps()
    item = deps.reviews.get(case_id)
    if item is not None:
        item.callback_token = callback_id
        deps.reviews.put(item)


# --------------------------------------------------------------------------- #
# Local driver — runs the workflow under the testing runner and answers the
# human-review wait via `decision_provider`.
# --------------------------------------------------------------------------- #
def _find_review_item(deps: Deps, callback_id: str, timeout: float = 5.0):
    """Poll for the pending ReviewItem the submitter bound to `callback_id`.

    There is a small race: the SDK emits `CallbackStarted` (making callback_id
    visible) *before* the submitter step persists it onto the item. We poll until
    the bound item appears, falling back to the sole pending item if needed.
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        pending = deps.reviews.list_pending()
        for item in pending:
            if item.callback_token == callback_id:
                return item
        time.sleep(0.02)
    pending = deps.reviews.list_pending()
    if len(pending) == 1:
        return pending[0]
    raise RuntimeError(f"No ReviewItem bound to callback {callback_id}")


def _run_local_sync(raw_email_key: str, deps: Deps, decision_provider, timeout: int = 30) -> Case:
    payload = json.dumps({"raw_email_key": raw_email_key})
    with DurableFunctionTestRunner(handler=handle_email_workflow, poll_interval=0.02) as runner:
        arn = runner.run_async(input=payload, timeout=timeout)
        resolved: set[str] = set()
        deadline = time.time() + timeout
        while time.time() < deadline:
            if runner._store.load(arn).is_complete:
                break
            callback_id = _pending_callback(runner, arn, resolved)
            if callback_id is not None:
                item = _find_review_item(deps, callback_id)
                decision = decision_provider(item.model_dump(mode="json"))
                runner.send_callback_success(
                    callback_id, result=json.dumps(decision).encode()
                )
                resolved.add(callback_id)
            time.sleep(0.02)
        result = runner.wait_for_result(arn, timeout=timeout)

    if result.status is not InvocationStatus.SUCCEEDED:
        raise RuntimeError(f"Durable workflow did not succeed: {result.status} ({result})")
    case_id = json.loads(result.result)
    case = deps.cases.get(case_id)
    if case is None:
        raise RuntimeError(f"Workflow completed but case {case_id} not found")
    return case


def _pending_callback(runner: DurableFunctionTestRunner, arn: str, resolved: set[str]) -> str | None:
    """Return the id of an unresolved pending review callback, if any."""
    try:
        history = runner._executor.get_execution_history(arn)
    except Exception:
        return None
    callback_id = _get_callback_id_from_events(history.events, name=CALLBACK_LOOKUP_NAME)
    if callback_id and callback_id not in resolved:
        return callback_id
    return None


async def run_local(raw_email_key: str, deps: Deps, decision_provider, **agent_kwargs) -> Case:
    """Drive `handle_email_workflow` under the durable test runner and return the
    resulting `Case`.

    `decision_provider(item_dict) -> {"decision": ..., "edited_body"?, "notes"?}`
    answers each human-review wait. The escalate path never queues a review, so
    `decision_provider` is never invoked there.

    The durable runner is blocking, so the whole drive runs on a worker thread
    (`asyncio.to_thread`) to keep the caller's event loop free.

    Test doubles may be bound either by passing them here as `agent_kwargs` or by
    calling `set_activity_deps(...)` beforehand; passing none here preserves any
    already-bound doubles rather than clearing them.
    """
    global _DEPS, _AGENT_KWARGS
    _DEPS = deps
    if agent_kwargs:
        _AGENT_KWARGS = agent_kwargs
    return await asyncio.to_thread(_run_local_sync, raw_email_key, deps, decision_provider)
