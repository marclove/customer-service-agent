"""Crash-recovery demo (PRD §10) — stakeholder narration.

Proves durability at the durable-workflow layer: a per-case workflow is driven
to the human-review wait-for-callback checkpoint, the process is CRASHED (its
Scheduler/Executor/CheckpointProcessor stack is torn down), a brand-new stack is
rebuilt against the SAME on-disk FileSystemExecutionStore (restart), the reviewer
APPROVES, and we verify exactly one email was sent and archived — no email lost,
none double-sent.

Run:  python scripts/crash_demo.py
Requires: LocalStack up on :4566 (docker compose up -d localstack).

The chat model is NOT authorized on this account, so the demo defaults to the
SCRIPTED offline path (deterministic LLM + stub judge/triage) — this is what
demonstrates durability and needs no live Bedrock. Set CRASH_DEMO_BEDROCK=1 to
attempt the real Bedrock chat model instead (will fail without model access).
"""

import sys
import pathlib
_REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT))
# The demo reads fixtures via relative paths (e.g. fixtures/emails/...), so make
# the script cwd-independent by running from the repo root regardless of the
# caller's working directory.
import os
os.chdir(_REPO_ROOT)

import json
import tempfile
import time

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

from csagent.bootstrap import bootstrap_local
from csagent.config import aws_client
from csagent.deps import Deps
from csagent.ingress.simulator import send_email_fixture
from csagent.workflow.durable import (
    handle_email_workflow,
    set_activity_deps,
)
from csagent.workflow.orchestrator import step_ingest

PAD = " Grounded padding for the length rule, deliberately dull."


def _log(phase: str, msg: str) -> None:
    """Print one narration line tagged with the demo phase (SETUP/EMAIL/RUN/CRASH/RESUME/APPROVE/VERIFY)."""
    print(f"  [{phase:<7}] {msg}", flush=True)


def _build_stack(store, handler):
    """Assemble a fresh Scheduler/CheckpointProcessor/Executor stack wired to
    ``store`` and ``handler`` (notes-durable-sdk §5). Called twice against the
    SAME on-disk ``store`` to simulate process 1 (pre-crash) and process 2
    (post-restart) sharing only durable state, never in-memory objects."""
    scheduler = Scheduler()
    scheduler.start()
    checkpoint_processor = CheckpointProcessor(store=store, scheduler=scheduler)
    service_client = InMemoryServiceClient(checkpoint_processor)
    invoker = InProcessInvoker(handler, service_client)
    executor = Executor(store=store, scheduler=scheduler, invoker=invoker,
                        checkpoint_processor=checkpoint_processor)
    checkpoint_processor.add_execution_observer(executor)
    return scheduler, executor


def _safe_load(store, arn, retries=50):
    """Poll ``store.load(arn)``, retrying past the brief window where a
    checkpoint write is in-flight and a raw read would observe a torn/partial
    file; re-raises the last error if the execution never settles."""
    last = None
    for _ in range(retries):
        try:
            return store.load(arn)
        except (ValueError, OSError) as exc:  # transient mid-write read
            last = exc
            time.sleep(0.02)
    raise last


def _setup_deps() -> Deps:
    """Build the Deps for the demo and bind the activity-side doubles (F10):
    real LocalStack-backed stores plus a fresh, throwaway ``sessions_dir``
    for gamelan's per-case JSONL event log either way, but the LLM/judge/
    triage sources depend on ``CRASH_DEMO_BEDROCK`` — live Bedrock if set,
    otherwise the same scripted offline sources the eval suite uses, so the
    demo is deterministic and needs no live model access by default."""
    deps = Deps.default()
    bootstrap_local(deps.cfg)
    from csagent.stores.fixtures import seed_all
    seed_all(deps.cfg)
    deps.cfg.sessions_dir = tempfile.mkdtemp(prefix="crash-demo-sessions-")

    if os.environ.get("CRASH_DEMO_BEDROCK") == "1":
        _log("SETUP", "CRASH_DEMO_BEDROCK=1 — using LIVE Bedrock chat + retriever")
        set_activity_deps(deps)  # no doubles -> real Bedrock path
        return deps

    _log("SETUP", "scripted offline path (deterministic LLM + stub judge/triage)")
    from tests.support import ScriptedLlmSource, text_part, tool_call_part
    from tests.test_agent_turn import StubRetriever, fake_judge
    from tests.test_review_queue import legit

    deps.retriever = StubRetriever()
    llm = ScriptedLlmSource(script=[
        [tool_call_part("c1", "lookup_order", {"order_id": "O-1001"})],
        [text_part("Your walnut side table is in transit near Denver [1]." + PAD * 3)],
    ])
    set_activity_deps(deps, llm_source=llm, judge_fn=fake_judge, triage_fn=legit)
    return deps


def main() -> int:
    """Run the full crash-recovery narration (F10): ingest an email, drive the
    durable workflow to the reviewer wait-for-callback, tear down the entire
    in-memory Scheduler/Executor/CheckpointProcessor stack (the "crash"),
    rebuild a brand-new stack against the same on-disk FileSystemExecutionStore
    (the "restart"), resolve the pending callback as an approval, and verify
    the resumed workflow sent and archived the reply exactly once. Returns 0
    on success (asserted via a chain of early-return 1s, one per phase) so
    ``sys.exit(main())`` reports a real process exit code."""
    print("\n=== PRD §10 crash-recovery demo: durable workflow layer ===\n")
    deps = _setup_deps()

    key = send_email_fixture("fixtures/emails/wismo_shipped.eml")
    _log("EMAIL", f"inbound email staged at s3://{deps.cfg.raw_bucket}/{key}"
         if hasattr(deps.cfg, "raw_bucket") else f"inbound email staged: {key}")

    # Ingest happens OUTSIDE the durable workflow (I1); the workflow takes the
    # already-created case_id as input.
    ingested = step_ingest(key, deps)
    storage_dir = tempfile.mkdtemp(prefix="crash-demo-store-")
    payload = json.dumps({"case_id": ingested.case_id})

    # ---- RUN: drive the workflow to the reviewer wait-for-callback. ----------
    print()
    _log("RUN", "process 1: FileSystemExecutionStore + Scheduler/Executor")
    store_a = FileSystemExecutionStore.create(storage_dir)
    scheduler_a, executor_a = _build_stack(store_a, handle_email_workflow)
    start_input = StartDurableExecutionInput(
        account_id="123456789012", function_name="cs-agent",
        function_qualifier="$LATEST", execution_name="crash-demo",
        execution_timeout_seconds=60, execution_retention_period_days=7,
        invocation_id=None, trace_fields={}, tenant_id="tenant-001", input=payload,
    )
    arn = executor_a.start_execution(start_input).execution_arn
    _log("RUN", f"execution started: {arn}")

    cb_before = None
    deadline = time.time() + 30
    while time.time() < deadline:
        try:
            hist = executor_a.get_execution_history(arn)
            cb_before = _get_callback_id_from_events(hist.events, name=None)
        except Exception:
            cb_before = None
        if cb_before:
            break
        time.sleep(0.02)
    if not cb_before:
        _log("RUN", "FAIL: workflow never reached the review checkpoint")
        return 1
    _log("RUN", "ingest -> agent turn -> queue done; SUSPENDED awaiting reviewer")

    # ---- CRASH: tear down the entire stack; only the disk store survives. -----
    print()
    _log("CRASH", "killing process 1 (scheduler/executor/checkpoint-processor gone)")
    scheduler_a.stop()
    del scheduler_a, executor_a, store_a
    _log("CRASH", "in-memory execution state destroyed; on-disk store persists")

    # ---- RESUME: brand-new stack, SAME store dir. ----------------------------
    print()
    _log("RESUME", "process 2: NEW Scheduler/Executor against the same store dir")
    store_b = FileSystemExecutionStore.create(storage_dir)
    scheduler_b, executor_b = _build_stack(store_b, handle_email_workflow)
    hist_b = executor_b.get_execution_history(arn)
    callback_id = _get_callback_id_from_events(hist_b.events, name=None)
    if not callback_id:
        _log("RESUME", "FAIL: pending callback not recoverable from persisted store")
        return 1
    _log("RESUME", f"recovered pending reviewer callback from history")

    # ---- APPROVE: resolve the callback; workflow sends + archives + closes. ---
    print()
    _log("APPROVE", "reviewer approves -> resolving callback with {'decision':'approve'}")
    executor_b.send_callback_success(
        callback_id, result=json.dumps({"decision": "approve"}).encode())
    deadline = time.time() + 30
    while time.time() < deadline:
        if _safe_load(store_b, arn).is_complete:
            break
        time.sleep(0.02)
    execution = _safe_load(store_b, arn)
    if execution.result.status is not InvocationStatus.SUCCEEDED:
        _log("APPROVE", f"FAIL: workflow ended {execution.result.status}")
        return 1
    case_id = json.loads(execution.result.result)
    scheduler_b.stop()
    _log("APPROVE", f"workflow resumed and completed for case {case_id}")

    # ---- VERIFY: exactly-once send, no lost email. ---------------------------
    print()
    case = deps.cases.get(case_id)
    if case is None or case.status != "closed":
        _log("VERIFY", f"FAIL: case not closed (status={getattr(case,'status',None)})")
        return 1
    _log("VERIFY", "case closed")

    review = deps.reviews.get(case_id)
    if review is None or review.decision != "approve":
        _log("VERIFY", "FAIL: ReviewItem missing or not approved")
        return 1
    _log("VERIFY", "exactly one ReviewItem, decision=approve")

    s3 = aws_client("s3", deps.cfg)
    listing = s3.list_objects_v2(Bucket=deps.cfg.outbound_bucket,
                                 Prefix=f"outbound/{case_id}/")
    objects = listing.get("Contents", [])
    if len(objects) != 1:
        _log("VERIFY", f"FAIL: expected 1 archived send, found {len(objects)}")
        return 1
    _log("VERIFY", f"exactly one archived outbound object: {objects[0]['Key']}")

    if not case.outbound_ref or case.outbound_ref != objects[0]["Key"]:
        _log("VERIFY", "FAIL: outbound_ref does not match the archived object")
        return 1
    _log("VERIFY", "case.outbound_ref matches the single archived send")

    print("\nPASS: no email lost, no email double-sent\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        print(f"\nFAIL: crash-recovery demo raised {type(exc).__name__}: {exc}\n")
        raise
