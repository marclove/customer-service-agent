# F8 — Reject & Redraft Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Reject-with-notes triggers a redraft turn on the *same persisted gamelan session* (the agent sees its prior draft and the reviewer's notes), re-queues the revised draft, and caps at 2 redrafts before routing to manual.

**Architecture:** `process_decision`'s reject branch replaces the F7 placeholder: check the cap (`turn_count >= 3` → manual), else run `run_agent_turn` with a reviewer-notes message. Session continuity is free — `load_or_create_runner` (F2) replays `sessions/{case_id}.jsonl`, and `run_agent_turn` skips triage when `turn_count > 0` (F5). A new `ReviewItem` (fresh callback token) replaces the decided one.

**Tech Stack:** existing session/orchestrator machinery; no new dependencies.

**Job story (PRD §2, F8):** When a reviewer rejects a draft with notes, the agent revises with full context of its prior attempt, so the second draft incorporates the feedback rather than starting over.

**Depends on:** F7.

## Global Constraints

- Python 3.11 (managed by mise); venv at `.venv`; install with `uv pip install -e ".[dev]"`.
- Package layout: src-layout, package `csagent` under `src/csagent/`; tests under `tests/`.
- Models: pydantic v2 `BaseModel`; timestamps ISO-8601 UTC.
- AWS (local): LocalStack at `http://localhost:4566`; clients via `csagent.config.aws_client` / `csagent.config.bedrock_client`.
- Resource names: tables `cs-cases`, `cs-review-items`, `cs-customers`, `cs-orders`; buckets `cs-inbound-emails`, `cs-outbound-archive`; bus `cs-events`.
- Gamelan session logs at `./sessions/{case_id}.jsonl`.
- Tests: pytest + pytest-asyncio; markers `localstack` and `bedrock`; default run excludes `bedrock`.
- Redraft cap: **2 redrafts** (PRD §4) — turn 3 rejection routes to `manual`.
- Commits: conventional commits.
- Durable-execution SDK integration happens ONLY in plan F10.

---

### Task 1: Redraft branch in process_decision

**Files:**
- Modify: `src/csagent/workflow/orchestrator.py`
- Test: `tests/test_redraft.py`

**Interfaces:**
- Consumes: `run_agent_turn` via `step_agent_turn(message=...)`, `step_queue`, `ReviewItemStore`, `CaseStore.get/set_status`, `Case.turn_count`.
- Produces:
  - `redraft_message(item: ReviewItem, notes: str | None) -> str` — the next user message on the session.
  - `MAX_TURNS = 3` module constant (1 initial draft + 2 redrafts).
  - `process_decision` reject branch: if `case.turn_count >= MAX_TURNS` → status `manual`; else status `redrafting`, run `step_agent_turn(case, deps, message=redraft_message(...), **agent_kwargs)`, then `step_queue` (case back to `pending_review`). An `escalate` outcome from a redraft turn cannot occur (triage is turn-1 only) — no branch needed.

- [ ] **Step 1: Write the failing test**

`tests/test_redraft.py`:

```python
import json

import pytest

from csagent.workflow.orchestrator import MAX_TURNS, process_decision
from tests.support import ScriptedLlmSource, text_part
from tests.test_agent_turn import fake_judge
from tests.test_review_queue import deps, legit, queue_one

pytestmark = pytest.mark.localstack

PAD = " Additional grounded detail for the reviewer, repeated to satisfy length."


async def test_reject_produces_revised_draft_on_same_session(deps):
    case, first = await queue_one(deps)
    revision = "Revised: your table left Denver on July 17 [1]." + PAD * 3
    llm2 = ScriptedLlmSource(script=[[text_part(revision)]])
    updated = await process_decision(
        case.case_id, "reject", deps, notes="Mention the July 17 Denver scan date.",
        llm_source=llm2, judge_fn=fake_judge)
    assert updated.status == "pending_review"
    assert updated.turn_count == 2
    item = deps.reviews.get(case.case_id)
    assert item.status == "pending_review"
    assert item.draft_body.startswith("Revised:")
    # Same session: the redraft turn's LLM request carries the prior draft.
    ctx = json.dumps(llm2.requests[-1])
    assert "Denver" in ctx and "Mention the July 17" in ctx


async def test_reject_cap_routes_to_manual(deps):
    case, _ = await queue_one(deps)
    for i in range(2):  # two allowed redrafts
        llm = ScriptedLlmSource(script=[[text_part(f"Redraft {i} [1]." + PAD * 3)]])
        await process_decision(case.case_id, "reject", deps, notes="again",
                               llm_source=llm, judge_fn=fake_judge)
    assert deps.cases.get(case.case_id).turn_count == MAX_TURNS
    # third reject exceeds the cap: no LLM call, straight to manual
    llm_never = ScriptedLlmSource(script=[])
    updated = await process_decision(case.case_id, "reject", deps, notes="enough",
                                     llm_source=llm_never, judge_fn=fake_judge)
    assert updated.status == "manual"
    assert llm_never.requests == []


async def test_new_review_item_gets_fresh_token(deps):
    case, _ = await queue_one(deps)
    token1 = deps.reviews.get(case.case_id).callback_token
    llm = ScriptedLlmSource(script=[[text_part("Redraft [1]." + PAD * 3)]])
    await process_decision(case.case_id, "reject", deps, notes="n",
                           llm_source=llm, judge_fn=fake_judge)
    assert deps.reviews.get(case.case_id).callback_token != token1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_redraft.py -v`
Expected: FAIL — `ImportError: MAX_TURNS` (and reject currently routes to `manual` unconditionally).

- [ ] **Step 3: Implement the redraft branch**

In `src/csagent/workflow/orchestrator.py`:

```python
MAX_TURNS = 3  # 1 initial draft + 2 redrafts (PRD §4)


def redraft_message(item: ReviewItem, notes: str | None) -> str:
    return (
        "A human reviewer REJECTED your previous draft. Write a fully revised "
        "reply that addresses their notes. Keep every rule from your original "
        "instructions (grounding, citations, tone, no promises).\n\n"
        f"Reviewer notes:\n{notes or '(none provided)'}"
    )
```

Replace the reject branch of `process_decision`:

```python
    if decision in ("approve", "edit"):
        deps.cases.set_status(case_id, "closed")   # F9: send + archive first
        return deps.cases.get(case_id)

    case = deps.cases.get(case_id)
    if case.turn_count >= MAX_TURNS:
        deps.cases.set_status(case_id, "manual")
        return deps.cases.get(case_id)

    deps.cases.set_status(case_id, "redrafting")
    case = deps.cases.get(case_id)
    result = await step_agent_turn(case, deps, message=redraft_message(item, notes), **agent_kwargs)
    step_queue(case, result, deps)
    return deps.cases.get(case_id)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_redraft.py tests/test_process_decision.py -v`
Expected: all PASS — note `test_process_decision.py`'s old reject expectation (if any asserts `manual` after a single reject) must be updated: single reject now yields `pending_review`.

- [ ] **Step 5: Full-suite regression**

Run: `pytest -v`
Expected: all green.

- [ ] **Step 6: Commit**

```bash
git add src/csagent/workflow/orchestrator.py tests/
git commit -m "feat: reject triggers capped redraft on the same session"
```

---

### Task 2: Live redraft check (Bedrock)

**Files:**
- Modify: `tests/test_bedrock_live.py` (append)

**Interfaces:**
- Consumes: everything above; real Bedrock.
- Produces: gold-set case 20's behavior verified live before F12 encodes it as a fixture.

- [ ] **Step 1: Append the live test**

```python
@pytest.mark.bedrock
async def test_redraft_incorporates_reviewer_notes(localstack, tmp_path):
    from csagent.stores.fixtures import seed_all
    from csagent.workflow.orchestrator import process_decision
    seed_all(localstack)
    deps = Deps.default()
    deps.cfg.sessions_dir = str(tmp_path)
    key = send_email_fixture("fixtures/emails/wismo_shipped.eml")
    case, _ = await process_inbound(key, deps)
    updated = await process_decision(
        case.case_id, "reject", deps,
        notes="Too vague. Include the exact date and city of the last tracking scan.")
    assert updated.status == "pending_review"
    revised = deps.reviews.get(case.case_id).draft_body
    assert "July 17" in revised or "Denver" in revised
```

- [ ] **Step 2: Run it**

Run: `pytest -m bedrock tests/test_bedrock_live.py -v` (dev credentials, LocalStack up, index built)
Expected: PASS.

- [ ] **Step 3: Commit**

```bash
git add tests/test_bedrock_live.py
git commit -m "test: live redraft incorporates reviewer notes"
```
