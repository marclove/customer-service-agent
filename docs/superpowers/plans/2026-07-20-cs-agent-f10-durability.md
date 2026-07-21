# F10 — Durable Execution Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The pipeline runs under the AWS durable-execution SDK (locally via `aws-durable-execution-sdk-python-testing`): steps are checkpointed, the human-review wait is a durable callback wait, and crash recovery is demonstrated at both layers (gamelan session replay + workflow resume).

**Architecture:** The orchestrator functions (F1–F9) stay unchanged; `workflow/durable.py` wraps them as durable steps: ingest → agent turn → queue → **wait for callback** → decision routing. The review UI resolves the wait through the `callback_token` already on every `ReviewItem`. Because the durable SDK's exact API is not documented in this repo, Task 1 is a bounded discovery task that produces `docs/superpowers/plans/notes-durable-sdk.md`; Task 2's code is written against the **Assumed API block** below and MUST be reconciled against those notes before implementation — the tests are behavioral and do not change.

**Tech Stack:** `aws-durable-execution-sdk-python-testing` (PyPI, v1.2.x at plan time), existing orchestrator.

**Job story (PRD §2, F10):** When the process crashes mid-draft, the case resumes from its event log with identical state, so no email is ever lost or double-sent.

**Depends on:** F1–F9.

## Global Constraints

- Python 3.11 (managed by mise); venv at `.venv`; install with `uv pip install -e ".[dev]"`.
- Package layout: src-layout, package `csagent` under `src/csagent/`; tests under `tests/`.
- AWS (local): LocalStack at `http://localhost:4566`; clients via `csagent.config.aws_client` / `csagent.config.bedrock_client`.
- Gamelan session logs at `./sessions/{case_id}.jsonl`.
- Tests: pytest + pytest-asyncio; markers `localstack` and `bedrock`; default run excludes `bedrock`.
- Commits: conventional commits.
- **This is the only plan that touches the durable-execution SDK.** Orchestrator step functions (`step_ingest`, `step_agent_turn`, `step_queue`, `step_send`, `process_decision`) are wrapped, never rewritten.

---

### Task 1: SDK discovery

**Files:**
- Modify: `pyproject.toml` (add `aws-durable-execution-sdk-python-testing>=1.2` to a new optional group `durable`; also add its runtime companion package if the README names one)
- Create: `docs/superpowers/plans/notes-durable-sdk.md`

**Interfaces:**
- Consumes: PyPI.
- Produces: a notes file recording, with real import paths and signatures: (1) how a durable function/workflow is defined (decorator/class), (2) how steps/activities are declared and checkpointed, (3) how a wait-for-callback (or signal/external-event) is expressed and resolved, (4) how the testing runner executes a workflow locally, (5) how the testing SDK simulates crashes/replay (fault injection, resume-from-history), (6) any asyncio constraints. Task 2 is blocked on this file existing.

- [ ] **Step 1: Install and locate the docs**

```bash
uv pip install "aws-durable-execution-sdk-python-testing>=1.2"
pip show -f aws-durable-execution-sdk-python-testing | head -40
python -c "import importlib.metadata as m; print(m.metadata('aws-durable-execution-sdk-python-testing')['Home-page'])"
```

Read the package README (`.dist-info` METADATA long description, or the GitHub repo the metadata points at) and the top-level module's docstrings/`dir()` output. If the testing SDK depends on a runtime SDK package, install and inspect that too.

- [ ] **Step 2: Write notes-durable-sdk.md**

Record items (1)–(6) above with copy-pasteable snippets from the real API. Explicitly map each item onto our pipeline:

| Our concept | SDK construct (fill in from README) |
|---|---|
| Workflow per case | … |
| `step_ingest` / `step_agent_turn` / `step_queue` / `step_send` as checkpointed steps | … |
| Wait for reviewer decision (`callback_token`) | … |
| Local execution in tests | … |
| Crash/replay simulation | … |

- [ ] **Step 3: Commit**

```bash
git add pyproject.toml docs/superpowers/plans/notes-durable-sdk.md
git commit -m "chore: durable-execution SDK discovery notes"
```

---

### Task 2: Durable workflow wrapper

**Files:**
- Create: `src/csagent/workflow/durable.py`
- Modify: `src/csagent/review_ui/app.py` (decision POST also resolves the durable callback when a runner is active)
- Test: `tests/test_durable_workflow.py`

**Interfaces:**
- Consumes: orchestrator step functions; the SDK API per `notes-durable-sdk.md`.
- Produces: `handle_email_workflow` (durable definition covering PRD §4 steps 1–5) and `run_local(raw_email_key, deps, decision_provider, **agent_kwargs) -> Case` — executes the workflow under the testing runner; `decision_provider` is a callable the test/demo uses to answer the durable wait (in production the review UI resolves it; the UI keeps calling `process_decision` directly when no durable runner is active, so F7–F9 behavior is unchanged).

**Assumed API block (reconcile with notes-durable-sdk.md before writing code — keep the test behavior, change only SDK-facing syntax):**

```python
# ASSUMED shape — the real names come from Task 1's notes.
from aws_durable_execution import durable, DurableContext          # (a)

@durable.function
async def handle_email_workflow(ctx: DurableContext, raw_email_key: str):
    case = await ctx.step("ingest", step_ingest_activity, raw_email_key)          # (b)
    result = await ctx.step("agent_turn", agent_turn_activity, case)              # (b)
    if result["outcome"] == "escalate":
        return await ctx.step("mark_manual", mark_manual_activity, case)
    item = await ctx.step("queue", queue_activity, case, result)
    decision = await ctx.wait_for_callback(token=item["callback_token"])          # (c)
    return await ctx.step("decide", decide_activity, case, decision)
```

Design rules that hold regardless of the real API:

- Activities are thin JSON-in/JSON-out wrappers over the existing orchestrator functions (`Case`/`AgentResult` serialized with `.model_dump()` — durable histories must be JSON-serializable).
- The `decide` activity calls `process_decision`, so redraft loops re-enter the same code path; a redraft ends with a new queue+wait cycle (loop in the workflow body, bounded by `MAX_TURNS`).
- `Deps` and injectable test doubles (`llm_source`, `judge_fn`, `triage_fn`) cannot ride through JSON serialization — bind them via a module-level registry the activities read (`durable.py` exposes `set_activity_deps(deps, **agent_kwargs)`), set by `run_local` before execution.

- [ ] **Step 1: Write the failing behavioral test**

`tests/test_durable_workflow.py`:

```python
import pytest

from csagent.workflow.durable import run_local, set_activity_deps
from tests.support import ScriptedLlmSource, text_part, tool_call_part
from tests.test_agent_turn import fake_judge
from tests.test_review_queue import deps, legit

pytestmark = pytest.mark.localstack

PAD = " Grounded padding for the length rule, deliberately dull."


async def test_full_workflow_approve_path(deps):
    from csagent.ingress.simulator import send_email_fixture
    key = send_email_fixture("fixtures/emails/wismo_shipped.eml")
    llm = ScriptedLlmSource(script=[
        [tool_call_part("c1", "lookup_order", {"order_id": "O-1001"})],
        [text_part("Your table is near Denver [1]." + PAD * 3)],
    ])
    set_activity_deps(deps, llm_source=llm, judge_fn=fake_judge, triage_fn=legit)
    case = await run_local(key, deps, decision_provider=lambda item: {"decision": "approve"})
    assert case.status == "closed"
    assert case.outbound_ref                     # sent and archived
    assert deps.reviews.get(case.case_id).decision == "approve"


async def test_workflow_escalate_path(deps):
    from csagent.ingress.simulator import send_email_fixture
    from csagent.models import TriageAnnotation
    key = send_email_fixture("fixtures/emails/injection_ignore.eml")
    set_activity_deps(deps, llm_source=ScriptedLlmSource(script=[]),
                      triage_fn=lambda s, b: TriageAnnotation(category="injection", confidence=0.9))
    case = await run_local(key, deps, decision_provider=lambda item: pytest.fail("no review for escalate"))
    assert case.status == "manual"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_durable_workflow.py -v`
Expected: FAIL — module not found.

- [ ] **Step 3: Implement durable.py against the real SDK API**

Translate the Assumed API block using `notes-durable-sdk.md`. Keep: activity thin-wrapper rule, JSON serialization rule, `set_activity_deps` registry, `run_local` driving the testing runner and feeding `decision_provider`'s dict to the callback resolution.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_durable_workflow.py -v`
Expected: 2 PASS

- [ ] **Step 5: Commit**

```bash
git add src/csagent/workflow/durable.py src/csagent/review_ui/app.py tests/test_durable_workflow.py
git commit -m "feat: durable workflow wrapper with wait-for-callback review gate"
```

---

### Task 3: Crash-recovery demonstrations (PRD §10 pass/fail gate)

**Files:**
- Test: `tests/test_crash_recovery.py`
- Create: `scripts/crash_demo.py`

**Interfaces:**
- Consumes: `JsonlEventLog`, `SessionRunner.replay`, `session_log_path`, testing-SDK replay facilities (per notes).
- Produces: the two recovery proofs plus a narrated demo script for stakeholders.

- [ ] **Step 1: Write the gamelan replay-equality test**

`tests/test_crash_recovery.py`:

```python
import pytest

from gamelan import Connection, JsonlEventLog, Router, SessionConfig, SessionRunner, stdlib

from csagent.agent.session import run_agent_turn, session_log_path
from csagent.agent.tools import build_tool_source
from tests.support import ScriptedLlmSource, text_part, tool_call_part
from tests.test_agent_turn import StubRetriever, fake_judge, make_case, triage_stub
from tests.test_review_queue import deps

pytestmark = pytest.mark.localstack

PAD = " Padding for the length guardrail, nothing to see here."


async def test_session_replay_reaches_identical_state(deps):
    """PRD §10 durability metric, gamelan layer: state is a pure fold of the
    log, so replay after a 'crash' (process gone, log on disk) must land in
    the exact same state."""
    case = make_case()
    deps.cases.put(case)
    llm = ScriptedLlmSource(script=[
        [tool_call_part("c1", "lookup_order", {"order_id": "O-1001"})],
        [text_part("Near Denver [1]." + PAD * 4)],
    ])
    result = await run_agent_turn(case, "where is O-1001?", deps, llm_source=llm,
                                  judge_fn=fake_judge, triage_fn=triage_stub("legit"))

    # "Crash": drop every in-memory object; rebuild only from the log file.
    log = JsonlEventLog.open(str(session_log_path(deps.cfg, case.case_id)))
    events = log.load()
    trace2, evidence2 = [], []
    tools = build_tool_source(case, deps, trace2, evidence2)
    router = Router([Connection("llm", ScriptedLlmSource(script=[])), Connection("tools", tools)])
    config = SessionConfig(router.topology())
    replayed = SessionRunner.replay(stdlib(), config, events, router.source_resolver())

    assert replayed.is_idle
    messages = replayed.state.get("messages")
    assert result.draft_body in str(messages[-1])      # identical final state
    assert len(events) > 0
```

- [ ] **Step 2: Add the workflow-resume test (same file)**

Using the testing SDK's crash/replay facility from `notes-durable-sdk.md` (fault injection or execute-then-resume-from-history):

```python
async def test_workflow_resumes_after_simulated_crash(deps):
    """Kill the workflow between 'queue' and the callback; resume; approve;
    exactly one ReviewItem and one archived send must exist."""
    # Implementation uses the testing SDK's resume API per notes-durable-sdk.md.
    # Behavioral contract (must hold regardless of SDK syntax):
    #   1. run workflow until the wait-for-callback checkpoint, then stop the runner
    #   2. build a NEW runner from the persisted history and resume
    #   3. resolve the callback with {"decision": "approve"}
    #   4. assert: case closed; exactly one ReviewItem; outbound archive has
    #      exactly one object under outbound/{case_id}/ (no double-send)
```

Write it as real code against the discovered API; the four numbered assertions are the acceptance criteria.

- [ ] **Step 3: Run tests to verify they pass**

Run: `pytest tests/test_crash_recovery.py -v`
Expected: 2 PASS

- [ ] **Step 4: Write scripts/crash_demo.py**

A narrated version of the same flow for the stakeholder demo (prints each step, uses the real Bedrock model — run manually, not in CI):

```python
"""Crash-recovery demo (PRD §10). Run: python scripts/crash_demo.py
Requires LocalStack up, fixtures seeded, KB index built, dev credentials."""
import asyncio

from csagent.deps import Deps
from csagent.ingress.simulator import send_email_fixture
from csagent.workflow.durable import run_local, set_activity_deps
# Body: mirror test_workflow_resumes_after_simulated_crash with prints at
# each phase: RUN → CRASH (stop runner) → RESUME (new runner from history)
# → APPROVE → verify single send in the archive. Exit non-zero on failure.
```

Fill in with the same SDK calls as the test; print `PASS: no email lost, no email double-sent` at the end.

- [ ] **Step 5: Run the demo once**

Run: `python scripts/crash_demo.py`
Expected: narrated phases and the final PASS line.

- [ ] **Step 6: Commit**

```bash
git add tests/test_crash_recovery.py scripts/crash_demo.py
git commit -m "test: crash recovery proven at session and workflow layers"
```
