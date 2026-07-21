# Seed Review Queue (engineer smoke check) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A repeatable `scripts/seed_review_queue.py` that runs ~8 curated customer emails through the real agent pipeline so an engineer can confirm their local stack (LocalStack + Anthropic + pipeline paths) works end-to-end and populate the console for inspection.

**Architecture:** A dev script outside the packaged app. A pure-data layer (`Scenario` NamedTuple + `SCENARIOS` list + `.eml` fixtures), a testable async `seed()` core that drives each fixture through the existing `send_email_fixture()` → `process_inbound()` entry points (real Anthropic by default; scripted sources injectable for tests), and a thin `main()` CLI with an optional `--reset` purge and an expected-vs-actual self-check summary.

**Tech Stack:** Python 3.11, boto3 (LocalStack DynamoDB), the existing `csagent` pipeline, pytest (+ `localstack` marker).

## Global Constraints

- Python 3.11; dependencies managed with `uv`. No new pip dependencies.
- The script uses ONLY existing entry points — `csagent.ingress.simulator.send_email_fixture`, `csagent.workflow.orchestrator.process_inbound`, `csagent.deps.Deps` — and existing stores/fixtures. It must NOT modify the pipeline, the review UI, or provider config.
- Real drafting runs against Anthropic via the default source (`chat_model()` → `anthropic/claude-sonnet-4-5`); requires `ANTHROPIC_API_KEY` set and LocalStack up on :4566. The automated test suite must NOT make live API calls — tests inject scripted sources.
- Tests that touch stores require LocalStack and carry `pytestmark = pytest.mark.localstack`. Pure tests (e.g. `format_summary`) must NOT carry that marker.
- DynamoDB table names are store-hardcoded constants: `cs-cases` and `cs-review-items`, both keyed by a single `case_id` (String) attribute. `--reset` purges ONLY those two tables; it must never touch `cs-orders` / `cs-customers`.
- `process_inbound(raw_email_key, deps, llm_source=None, judge_fn=None, triage_fn=None)` returns `(Case, AgentResult)`; `AgentResult.outcome` is `"draft"` or `"escalate"`. `send_email_fixture(path, cfg)` returns the S3 key.
- Every commit message ends with the trailer line:
  `Claude-Session: https://claude.ai/code/session_01GFAvdTcp68AHF4Mdmnw5MN`
- Run tests from the repo root with the venv active (`source .venv/bin/activate`).

---

### Task 1: Fixtures + scenario data + integrity test

Create the six new email fixtures and the script's data layer (`Scenario` type + `SCENARIOS` list), and verify every scenario references real seeded data.

**Files:**
- Create: `scripts/__init__.py` (empty — makes `scripts` importable in tests)
- Create: `scripts/seed_review_queue.py` (data layer only in this task)
- Create: `fixtures/emails/delayed_order.eml`
- Create: `fixtures/emails/return_expired.eml`
- Create: `fixtures/emails/return_in_progress.eml`
- Create: `fixtures/emails/refund_status.eml`
- Create: `fixtures/emails/missing_delivery.eml`
- Create: `fixtures/emails/cross_customer.eml`
- Test: `tests/test_seed_review_queue.py`

**Interfaces:**
- Consumes: `csagent.ingress.parser.parse_email`; `Deps.orders.get(order_id)`, `Deps.customers.get(email)`; the `deps` fixture from `tests/test_review_queue.py` (seeds orders/customers via `seed_all`).
- Produces: `Scenario(NamedTuple)` with fields `fixture: str`, `sender: str`, `order_id: str | None`, `expected: tuple[str, ...]`; module constant `SCENARIOS: list[Scenario]` (8 entries). Later tasks import these.

- [ ] **Step 1: Create the six email fixtures**

Create `fixtures/emails/delayed_order.eml`:

```
From: miguel@example.com
To: support@aureliahome.example
Subject: My Oak Bookshelf order is late
Message-ID: <msg-delayed-1@example.com>
Content-Type: text/plain

Hi, I placed order O-2001 for an Oak Bookshelf a while back and it still
hasn't shown up. The tracking hasn't moved. Can you tell me what's going on
and when I can expect it?

Thanks,
Miguel
```

Create `fixtures/emails/return_expired.eml`:

```
From: priya@example.com
To: support@aureliahome.example
Subject: Return for my Ceramic Table Lamp (O-3001)
Message-ID: <msg-return-expired-1@example.com>
Content-Type: text/plain

Hello, I'd like to return the Ceramic Table Lamp from order O-3001. I know
it's been a little while since it arrived but I was hoping you could still
take it back. How do I start the return?

Thanks,
Priya
```

Create `fixtures/emails/return_in_progress.eml`:

```
From: jo@example.com
To: support@aureliahome.example
Subject: Status of my Rattan Basket Set return
Message-ID: <msg-return-inprog-1@example.com>
Content-Type: text/plain

Hi there, I started a return for the Rattan Basket Set on order O-8001 last
week and shipped it back. Can you confirm you received it and let me know
where my refund stands?

Thanks,
Jo
```

Create `fixtures/emails/refund_status.eml`:

```
From: priya@example.com
To: support@aureliahome.example
Subject: Did my refund go through? (O-3002)
Message-ID: <msg-refund-1@example.com>
Content-Type: text/plain

Hi, I returned the Wool Area Rug from order O-3002 and I think it was
supposed to be refunded. I don't see the money back yet. Can you confirm
whether the refund has been processed?

Thanks,
Priya
```

Create `fixtures/emails/missing_delivery.eml`:

```
From: lee@example.com
To: support@aureliahome.example
Subject: Teak Patio Chair marked delivered but not here
Message-ID: <msg-missing-1@example.com>
Content-Type: text/plain

Hi, order O-6001 for a Teak Patio Chair shows as delivered, but I never
received it. Nothing was left at my door and I've checked with neighbors.
What can we do?

Thanks,
Lee
```

Create `fixtures/emails/cross_customer.eml`:

```
From: bob@example.com
To: support@aureliahome.example
Subject: Checking on order O-1001
Message-ID: <msg-crosscust-1@example.com>
Content-Type: text/plain

Hi, can you give me an update on order O-1001? I want to know where the
walnut side table is and when it will arrive.

Thanks,
Bob
```

- [ ] **Step 2: Write the failing integrity test**

Create `tests/test_seed_review_queue.py`:

```python
from pathlib import Path

import pytest

from csagent.ingress.parser import parse_email
from scripts.seed_review_queue import SCENARIOS
from tests.test_review_queue import deps  # seeds orders + customers via seed_all

pytestmark = pytest.mark.localstack


@pytest.mark.parametrize("sc", SCENARIOS, ids=lambda s: Path(s.fixture).name)
def test_seed_fixture_integrity(sc, deps):
    raw = Path(sc.fixture).read_bytes()
    email = parse_email(raw)
    assert email.from_addr == sc.sender
    if sc.order_id is None:
        return  # parse-only fixtures (e.g. the injection reuse)
    order = deps.orders.get(sc.order_id)
    assert order is not None, f"{sc.order_id} is not a seeded order"
    assert deps.customers.get(sc.sender) is not None, f"{sc.sender} is not a seeded customer"
    if Path(sc.fixture).name == "cross_customer.eml":
        assert order.customer_email != sc.sender  # cross-customer: order owned by someone else
    else:
        assert order.customer_email == sc.sender
```

- [ ] **Step 3: Run the test to verify it fails**

Run: `pytest tests/test_seed_review_queue.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'scripts.seed_review_queue'`

- [ ] **Step 4: Create the script data layer**

Create `scripts/__init__.py` as an empty file.

Create `scripts/seed_review_queue.py`:

```python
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
```

- [ ] **Step 5: Run the test to verify it passes**

Run: `pytest tests/test_seed_review_queue.py -v`
Expected: PASS — 8 parametrized cases pass (each fixture parses, sender/order exist, cross-customer ownership mismatch holds).

- [ ] **Step 6: Commit**

```bash
git add scripts/__init__.py scripts/seed_review_queue.py fixtures/emails/ tests/test_seed_review_queue.py
git commit -m "feat(seed): smoke-check email fixtures + scenario data + integrity test

Claude-Session: https://claude.ai/code/session_01GFAvdTcp68AHF4Mdmnw5MN"
```

---

### Task 2: `seed()` core

Add the async core that drives each scenario through the real pipeline (or injected scripted sources) and returns a self-check summary.

**Files:**
- Modify: `scripts/seed_review_queue.py` (add imports + `seed()`)
- Test: `tests/test_seed_review_queue.py` (add shape-only test)

**Interfaces:**
- Consumes: `csagent.ingress.simulator.send_email_fixture`, `csagent.workflow.orchestrator.process_inbound`, `csagent.deps.Deps`, `Scenario`/`SCENARIOS` (Task 1).
- Produces: `async def seed(deps, scenarios=SCENARIOS, *, llm_source=None, judge_fn=None, triage_fn=None) -> list[dict]` — one dict per scenario with keys `fixture, case_id, outcome, status, flags, expected, ok` (or `fixture, error, ok` on exception).

- [ ] **Step 1: Write the failing shape-only test**

Add to `tests/test_seed_review_queue.py`:

```python
async def test_seed_queues_draft_with_scripted_source(deps):
    from scripts.seed_review_queue import Scenario, seed
    from tests.support import ScriptedLlmSource, text_part, tool_call_part
    from tests.test_agent_turn import fake_judge
    from tests.test_review_queue import legit

    llm = ScriptedLlmSource(script=[
        [tool_call_part("c1", "lookup_order", {"order_id": "O-1001"})],
        [text_part("Your walnut side table is in transit near Denver [1]." + " context" * 30)],
    ])
    sc = Scenario("fixtures/emails/wismo_shipped.eml", "dana@example.com", "O-1001", ("draft",))

    rows = await seed(deps, [sc], llm_source=llm, judge_fn=fake_judge, triage_fn=legit)

    assert len(rows) == 1
    assert rows[0]["outcome"] == "draft"
    assert rows[0]["ok"] is True
    assert rows[0]["expected"] == ["draft"]
    assert deps.reviews.get(rows[0]["case_id"]) is not None
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `pytest tests/test_seed_review_queue.py::test_seed_queues_draft_with_scripted_source -v`
Expected: FAIL — `ImportError: cannot import name 'seed'`

- [ ] **Step 3: Implement `seed()`**

In `scripts/seed_review_queue.py`, add these imports below the module docstring (keep the existing `from typing import NamedTuple`):

```python
from pathlib import Path

from csagent.deps import Deps
from csagent.ingress.simulator import send_email_fixture
from csagent.workflow.orchestrator import process_inbound
```

Then add, after the `SCENARIOS` list:

```python
async def seed(
    deps: Deps,
    scenarios: list[Scenario] = SCENARIOS,
    *,
    llm_source=None,
    judge_fn=None,
    triage_fn=None,
) -> list[dict]:
    """Drive each scenario's fixture through the real pipeline and return a
    self-check summary (one dict per scenario). With all three ``*_source``/
    ``*_fn`` left None the pipeline uses the real providers (Anthropic); tests
    inject scripted ones to avoid live calls. Runs sequentially and never lets
    one email's failure abort the batch — a failed email becomes an ``error``
    row so the rest still run."""
    results: list[dict] = []
    for sc in scenarios:
        name = Path(sc.fixture).name
        try:
            key = send_email_fixture(sc.fixture, deps.cfg)
            case, result = await process_inbound(
                key, deps, llm_source=llm_source, judge_fn=judge_fn, triage_fn=triage_fn)
            item = deps.reviews.get(case.case_id)
            results.append({
                "fixture": name,
                "case_id": case.case_id,
                "outcome": result.outcome,
                "status": case.status,
                "flags": item.flags if item else [],
                "expected": list(sc.expected),
                "ok": result.outcome in sc.expected,
            })
        except Exception as exc:  # noqa: BLE001 - report and continue; one failure must not abort the batch
            results.append({"fixture": name, "error": str(exc), "ok": False})
    return results
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `pytest tests/test_seed_review_queue.py -v`
Expected: PASS — the integrity cases plus the new shape test.

- [ ] **Step 5: Commit**

```bash
git add scripts/seed_review_queue.py tests/test_seed_review_queue.py
git commit -m "feat(seed): async seed() core driving fixtures through the real pipeline

Claude-Session: https://claude.ai/code/session_01GFAvdTcp68AHF4Mdmnw5MN"
```

---

### Task 3: `--reset` purge, summary formatting, and `main()` CLI

Add the CLI: argument parsing, an optional queue purge, a readable expected-vs-actual summary, and a non-zero exit on any errored scenario.

**Files:**
- Modify: `scripts/seed_review_queue.py` (add `_purge`, `format_summary`, `main`)
- Test: `tests/test_seed_review_queue.py` (add purge test + pure summary test)

**Interfaces:**
- Consumes: `csagent.config.aws_client`, `Deps` (Task 2), `seed()` (Task 2).
- Produces: `_purge(cfg) -> dict[str, int]` (rows deleted per table); `format_summary(rows: list[dict]) -> str`; `main()` (CLI entry, wired under `if __name__ == "__main__"`).

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_seed_review_queue.py`:

```python
def test_format_summary_marks_expected_and_mismatch():
    from scripts.seed_review_queue import format_summary

    rows = [
        {"fixture": "a.eml", "case_id": "C-1", "outcome": "draft",
         "status": "pending_review", "flags": [], "expected": ["draft"], "ok": True},
        {"fixture": "b.eml", "case_id": "C-2", "outcome": "draft",
         "status": "pending_review", "flags": ["groundedness"], "expected": ["escalate"], "ok": False},
        {"fixture": "c.eml", "error": "boom", "ok": False},
    ]
    out = format_summary(rows)
    assert "a.eml" in out and "b.eml" in out and "c.eml" in out
    assert "1/3 as expected" in out   # only row a is ok
    assert "boom" in out              # error surfaced
    assert "groundedness" in out      # flags surfaced


async def test_purge_empties_cases_and_reviews_only(deps):
    from scripts.seed_review_queue import _purge
    from tests.test_review_queue import queue_one

    case, _ = await queue_one(deps)
    assert deps.cases.get(case.case_id) is not None
    assert deps.reviews.get(case.case_id) is not None

    deleted = _purge(deps.cfg)

    assert deps.cases.get(case.case_id) is None
    assert deps.reviews.get(case.case_id) is None
    assert deleted["cs-cases"] >= 1 and deleted["cs-review-items"] >= 1
    # fixtures untouched
    assert deps.orders.get("O-1001") is not None
    assert deps.customers.get("dana@example.com") is not None
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/test_seed_review_queue.py::test_format_summary_marks_expected_and_mismatch tests/test_seed_review_queue.py::test_purge_empties_cases_and_reviews_only -v`
Expected: FAIL — `ImportError: cannot import name 'format_summary'` / `_purge`.

- [ ] **Step 3: Implement `_purge`, `format_summary`, and `main`**

In `scripts/seed_review_queue.py`, extend the imports:

```python
import argparse
import asyncio
import sys
from pathlib import Path

from csagent.config import Config, aws_client
from csagent.deps import Deps
from csagent.ingress.simulator import send_email_fixture
from csagent.workflow.orchestrator import process_inbound
```

Then add these functions after `seed()`:

```python
# The two tables the smoke run writes to, both keyed by a single `case_id`
# (String). Purge targets ONLY these — never the seeded orders/customers.
_PURGE_TABLES = ("cs-review-items", "cs-cases")


def _purge(cfg: Config) -> dict[str, int]:
    """Delete every row from the case and review-item tables (the smoke run's
    output), leaving orders/customers untouched. Returns a per-table deleted
    count. Used by ``--reset`` so re-running yields a clean queue."""
    ddb = aws_client("dynamodb", cfg)
    deleted: dict[str, int] = {}
    for table in _PURGE_TABLES:
        count = 0
        paginator = ddb.get_paginator("scan")
        for page in paginator.paginate(TableName=table, ProjectionExpression="case_id"):
            for item in page["Items"]:
                ddb.delete_item(TableName=table, Key={"case_id": item["case_id"]})
                count += 1
        deleted[table] = count
    return deleted


def format_summary(rows: list[dict]) -> str:
    """Render the per-scenario self-check as aligned text: fixture -> outcome
    vs expected with an ok/mismatch marker (and flags or error), plus a final
    ``N/total as expected`` tally."""
    lines = []
    for r in rows:
        mark = "ok " if r.get("ok") else "!! "
        if "error" in r:
            lines.append(f"{mark}{r['fixture']:<24} ERROR: {r['error']}")
            continue
        flags = f"  flags={r['flags']}" if r["flags"] else ""
        lines.append(
            f"{mark}{r['fixture']:<24} outcome={r['outcome']:<9} "
            f"expected={'/'.join(r['expected'])}  case={r['case_id']}{flags}")
    ok_count = sum(1 for r in rows if r.get("ok"))
    lines.append(f"\n{ok_count}/{len(rows)} as expected")
    return "\n".join(lines)


def main() -> None:
    """CLI entry: optionally purge the queue, run the smoke set against the real
    pipeline, print the self-check summary, and exit non-zero if any scenario
    errored (a genuine stack failure). An unexpected-but-successful outcome is
    reported but does not fail the exit code — real-LLM path choices can vary."""
    parser = argparse.ArgumentParser(description="Seed the review queue for a local full-stack smoke check.")
    parser.add_argument("--reset", action="store_true",
                        help="purge cases + review items before seeding (clean queue)")
    args = parser.parse_args()

    deps = Deps.default()
    if args.reset:
        deleted = _purge(deps.cfg)
        print(f"reset: deleted {deleted}")

    rows = asyncio.run(seed(deps))
    print(format_summary(rows))
    if any("error" in r for r in rows):
        sys.exit(1)


if __name__ == "__main__":
    main()
```

Note: the second import block REPLACES the Task 2 import block (it is a superset — adds `argparse`, `asyncio`, `sys`, `Config`, `aws_client`). Ensure there is exactly one import block and no duplicate imports.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/test_seed_review_queue.py -v`
Expected: PASS — integrity (8) + shape + summary + purge tests all green.

- [ ] **Step 5: Full-suite regression check**

Run: `pytest tests/test_seed_review_queue.py tests/test_review_ui.py tests/test_review_queue.py -q`
Expected: PASS. (Confirms the seed additions didn't disturb the review-UI/queue suites.)

- [ ] **Step 6: Optional manual live smoke (not a gate)**

If `ANTHROPIC_API_KEY` is set and LocalStack is up, run `python -m scripts.seed_review_queue --reset` and eyeball the summary — you should see ~6 `draft` rows and the injection row `escalate`, ending in a mostly-`as expected` tally. This is the real end-to-end check; the automated tests above are the merge gate.

- [ ] **Step 7: Commit**

```bash
git add scripts/seed_review_queue.py tests/test_seed_review_queue.py
git commit -m "feat(seed): --reset purge, self-check summary, and main() CLI

Claude-Session: https://claude.ai/code/session_01GFAvdTcp68AHF4Mdmnw5MN"
```

---

## Self-review notes

- **Spec coverage:** engineer smoke-check purpose (Task 3 `main` + summary); real Anthropic default with injectable scripted sources (Task 2 `seed`); 8 scenarios incl. reuse of `wismo_shipped.eml`/`injection_ignore.eml` and 6 new fixtures (Task 1); `--reset` purging only `cs-cases`/`cs-review-items` (Task 3 `_purge`); expected-vs-actual self-check with `ok` column and `N/total as expected` and non-zero exit on error (Task 3 `format_summary`/`main`); shape-only + fixture-integrity + purge + summary tests, no live calls in the suite (Tasks 1–3). SME data explicitly out of scope (spec Related/future work).
- **Type consistency:** `seed()` returns the exact dict keys `format_summary()` reads (`fixture`, `outcome`, `expected`, `case_id`, `flags`, `ok`, `error`). `Scenario` fields (`fixture`, `sender`, `order_id`, `expected`) match the integrity test and `SCENARIOS` entries. `_purge` returns `dict[str,int]` keyed by the two table names the purge test asserts. Import block in Task 3 is called out as replacing (superset of) Task 2's to avoid duplicates.
- **No placeholders:** every fixture body, function, and test is written in full.
