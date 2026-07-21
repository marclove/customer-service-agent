"""PRD §10 durability pass/fail gate — crash-recovery proofs.

Two layers are proven here:

1. **Gamelan session layer** (`test_session_replay_reaches_identical_state`):
   session state is a pure fold of the JSONL event log, so after a "crash"
   (process gone, only the log survives on disk) a runner rebuilt *solely* from
   the log via ``SessionRunner.resume`` must land in the exact same final state
   (same last draft) as the live runner.

2. **Durable workflow layer** (`test_workflow_resumes_after_simulated_crash`):
   the crash is simulated for real per ``docs/superpowers/plans/notes-durable-sdk.md``
   §5 — a *persistent* ``FileSystemExecutionStore`` plus tearing down the
   Scheduler/Executor/CheckpointProcessor stack (process death) and rebuilding a
   fresh stack against the same on-disk store (restart). The SDK's own
   per-invocation "reload Execution from store + skip already-checkpointed step
   bodies" behaviour is the replay guarantee. After the resume the four PRD §10
   acceptance criteria are asserted: case closed; exactly one ReviewItem;
   exactly one archived outbound object (no double-send); no lost email.
"""

import json
import time

import pytest

from gamelan import (
    Connection,
    JsonlEventLog,
    OutboundCheckEntry,
    Router,
    SessionConfig,
    SessionRunner,
    stdlib,
)

from aws_durable_execution_sdk_python.execution import InvocationStatus
from aws_durable_execution_sdk_python_testing.checkpoint.processor import CheckpointProcessor
from aws_durable_execution_sdk_python_testing.client import InMemoryServiceClient
from aws_durable_execution_sdk_python_testing.executor import (
    Executor,
    StartDurableExecutionInput,
)
from aws_durable_execution_sdk_python_testing.invoker import InProcessInvoker
from aws_durable_execution_sdk_python_testing.runner import _get_callback_id_from_events
from aws_durable_execution_sdk_python_testing.scheduler import Scheduler
from aws_durable_execution_sdk_python_testing.stores.filesystem import FileSystemExecutionStore

from csagent.agent.session import (
    extract_last_text,
    run_agent_turn,
    session_log_path,
)
from csagent.agent.tools import build_tool_source
from csagent.config import aws_client
from csagent.guardrails.tool_args import ToolArgCheck
from csagent.workflow import durable as durable_module
from csagent.workflow.durable import (
    handle_email_workflow,
    set_activity_deps,
)
from csagent.workflow.orchestrator import step_ingest
from tests.support import ScriptedLlmSource, text_part, tool_call_part
from tests.test_agent_turn import fake_judge, make_case, triage_stub
from tests.test_review_queue import deps, legit

pytestmark = pytest.mark.localstack

PAD = " Padding for the length guardrail, nothing to see here."


# --------------------------------------------------------------------------- #
# 1. Gamelan session layer — replay from the JSONL log reaches identical state.
# --------------------------------------------------------------------------- #
async def test_session_replay_reaches_identical_state(deps):
    """State is a pure fold of the log, so replay after a 'crash' (process gone,
    log on disk) must land in the exact same state / same last draft."""
    case = make_case()
    deps.cases.put(case)
    llm = ScriptedLlmSource(script=[
        [tool_call_part("c1", "lookup_order", {"order_id": "O-1001"})],
        [text_part("Near Denver [1]." + PAD * 4)],
    ])
    result = await run_agent_turn(case, "where is O-1001?", deps, llm_source=llm,
                                  judge_fn=fake_judge, triage_fn=triage_stub("legit"))
    assert result.draft_body  # a draft was produced by the live turn

    # "Crash": drop every in-memory object; rebuild ONLY from the on-disk log.
    log = JsonlEventLog.open(session_log_path(deps.cfg, case.case_id))
    events = log.load()
    assert len(events) > 0

    # Rebuild the same kernel topology (tools + llm connections, ToolRequest
    # outbound check) so resume folds the persisted events identically. No
    # dispatch/LLM call happens during resume — the scripted source is empty.
    trace2, evidence2 = [], []
    tools = build_tool_source(case, deps, trace2, evidence2)
    router = Router([
        Connection("llm", ScriptedLlmSource(script=[])),
        Connection("tools", tools),
    ])
    outbound_checks = [OutboundCheckEntry(request_type="ToolRequest",
                                          source_id="tools", check=ToolArgCheck())]
    config = SessionConfig(router.topology(outbound_checks))
    replayed = SessionRunner.resume(stdlib(), config, events)

    # Identical final state: idle, same message tail, byte-identical last draft.
    assert replayed.is_idle
    messages = replayed.get_state().get("messages")
    assert messages, "replayed runner has no messages"
    assert result.draft_body in str(messages[-1])
    assert extract_last_text(replayed) == result.draft_body


# --------------------------------------------------------------------------- #
# 2. Durable workflow layer — resume from a persistent store across a rebuilt
#    executor (a real simulated process crash), then exactly-once verification.
# --------------------------------------------------------------------------- #
def _build_stack(store, handler):
    """Build a fresh low-level durable stack pointed at ``store`` (notes §5).

    Returns ``(scheduler, executor)``. Tearing the scheduler down and building a
    new stack against the same on-disk store simulates a process crash+restart.
    """
    scheduler = Scheduler()
    scheduler.start()
    checkpoint_processor = CheckpointProcessor(store=store, scheduler=scheduler)
    service_client = InMemoryServiceClient(checkpoint_processor)
    invoker = InProcessInvoker(handler, service_client)
    executor = Executor(store=store, scheduler=scheduler, invoker=invoker,
                        checkpoint_processor=checkpoint_processor)
    checkpoint_processor.add_execution_observer(executor)
    return scheduler, executor


def _start_input(payload: str) -> StartDurableExecutionInput:
    return StartDurableExecutionInput(
        account_id="123456789012", function_name="test-function",
        function_qualifier="$LATEST", execution_name="crash-recovery-exec",
        execution_timeout_seconds=60, execution_retention_period_days=7,
        invocation_id=None, trace_fields={}, tenant_id="tenant-001", input=payload,
    )


def _poll_pending_callback(executor, arn, timeout=30.0):
    """Poll execution history until the review wait-for-callback is pending."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            history = executor.get_execution_history(arn)
            cb = _get_callback_id_from_events(history.events, name=None)
        except Exception:
            cb = None
        if cb:
            return cb
        time.sleep(0.02)
    return None


def _safe_load(store, arn, retries=50):
    """Load the persisted Execution, tolerating a transient read/write race:
    the FileSystemExecutionStore writes one JSON file per execution, so a poll
    that reads mid-write can see an empty/partial file. Retry briefly."""
    last_exc = None
    for _ in range(retries):
        try:
            return store.load(arn)
        except (ValueError, OSError) as exc:  # JSONDecodeError is a ValueError
            last_exc = exc
            time.sleep(0.02)
    raise last_exc


def _poll_complete(store, arn, timeout=30.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _safe_load(store, arn).is_complete:
            return True
        time.sleep(0.02)
    return False


async def test_workflow_resumes_after_simulated_crash(deps, tmp_path, monkeypatch):
    """Kill the workflow at the wait-for-callback checkpoint, rebuild a fresh
    executor against the same persistent store (process crash+restart), resume,
    approve — exactly one ReviewItem and one archived send must exist."""
    from csagent.ingress.simulator import send_email_fixture

    # Exactly-once proof for the queue step: `cs-review-items` is keyed by
    # case_id, so a bugged re-queue on resume would OVERWRITE the row (not add
    # one) and the `Count == 1` scan below would stay green even with a real
    # double-queue bug. Wrap the actual `step_queue` body referenced by
    # `queue_activity` (durable.py resolves the name at call time from its own
    # module globals, so patching it here is visible to the workflow) so we
    # count real invocations of the queueing step across BOTH processes
    # (pre-crash run + post-crash resume). This is the genuine no-double-queue
    # proof; if the durable SDK ever re-executed a checkpointed step body on
    # resume, this counter -- unlike the row-count scan -- would catch it.
    queue_step_calls: list[str] = []
    original_step_queue = durable_module.step_queue

    def counting_step_queue(case, result, deps_):
        queue_step_calls.append(case.case_id)
        return original_step_queue(case, result, deps_)

    monkeypatch.setattr(durable_module, "step_queue", counting_step_queue)

    key = send_email_fixture("fixtures/emails/wismo_shipped.eml")
    llm = ScriptedLlmSource(script=[
        [tool_call_part("c1", "lookup_order", {"order_id": "O-1001"})],
        [text_part("Your table is near Denver [1]." + PAD * 3)],
    ])
    set_activity_deps(deps, llm_source=llm, judge_fn=fake_judge, triage_fn=legit)

    # Ingest happens OUTSIDE the durable workflow (I1); the workflow takes the
    # already-created case_id as input.
    ingested = step_ingest(key, deps)
    storage_dir = str(tmp_path / "durable-store")
    payload = json.dumps({"case_id": ingested.case_id})

    # --- Process 1: run until suspended on the reviewer callback, then crash. --
    store_a = FileSystemExecutionStore.create(storage_dir)
    scheduler_a, executor_a = _build_stack(store_a, handle_email_workflow)
    arn = executor_a.start_execution(_start_input(payload)).execution_arn
    callback_before = _poll_pending_callback(executor_a, arn)
    assert callback_before, "workflow never reached the wait-for-callback checkpoint"
    assert not _safe_load(store_a, arn).is_complete  # suspended, not finished

    # CRASH: this process's scheduler/executor/checkpoint-processor are gone.
    # Only the on-disk FileSystemExecutionStore survives.
    scheduler_a.stop()
    del scheduler_a, executor_a, store_a

    # --- Process 2: brand-new stack, SAME on-disk store; resume + approve. -----
    store_b = FileSystemExecutionStore.create(storage_dir)
    scheduler_b, executor_b = _build_stack(store_b, handle_email_workflow)
    history = executor_b.get_execution_history(arn)
    callback_id = _get_callback_id_from_events(history.events, name=None)
    assert callback_id, "pending callback not recoverable from the persisted store"

    executor_b.send_callback_success(
        callback_id, result=json.dumps({"decision": "approve"}).encode())
    assert _poll_complete(store_b, arn), "workflow did not complete after resume"

    execution = _safe_load(store_b, arn)
    assert execution.result.status is InvocationStatus.SUCCEEDED
    case_id = json.loads(execution.result.result)
    scheduler_b.stop()

    # --- The four PRD §10 acceptance criteria --------------------------------- #
    # (1) case closed
    case = deps.cases.get(case_id)
    assert case is not None and case.status == "closed"

    # (2) sanity check only: one ReviewItem row exists for the case. NOTE this
    #     does NOT by itself prove single-execution of the queue step -- the
    #     table is keyed by case_id, so a bugged re-queue on resume would
    #     OVERWRITE this row (not add a second one) and `Count == 1` would
    #     stay green regardless. The real exactly-once proof is the
    #     `queue_step_calls` counter asserted below, which counts actual
    #     invocations of the queueing step body across the crash+resume.
    from csagent.stores.dynamo import _scan_all

    rows = _scan_all(deps.reviews._ddb, TableName="cs-review-items",
                     FilterExpression="case_id = :c",
                     ExpressionAttributeValues={":c": {"S": case_id}})
    assert len(rows) == 1
    review = deps.reviews.get(case_id)
    assert review is not None and review.decision == "approve"

    # (2b) REAL exactly-once proof: the queue step's body ran exactly once
    #      across the entire run -- process 1 (pre-crash) plus process 2
    #      (post-crash resume) combined -- so the durable SDK's "skip
    #      already-checkpointed step bodies on replay" guarantee actually held
    #      and the reviewer was never re-queued a duplicate draft.
    assert queue_step_calls == [case_id], (
        f"expected the queue step to run exactly once for {case_id}, "
        f"got {len(queue_step_calls)} calls: {queue_step_calls}"
    )

    # (3) exactly ONE archived outbound object under outbound/{case_id}/ — the
    #     send ran exactly once across the crash (no double-send).
    s3 = aws_client("s3", deps.cfg)
    listing = s3.list_objects_v2(Bucket=deps.cfg.outbound_bucket,
                                 Prefix=f"outbound/{case_id}/")
    objects = listing.get("Contents", [])
    assert len(objects) == 1, f"expected 1 archived send, got {len(objects)}"

    # (4) no lost email: the reply was actually sent + archived (outbound_ref set)
    #     and points at the single archived object.
    assert case.outbound_ref
    assert case.outbound_ref == objects[0]["Key"]
