# Seed review queue — design

**Date:** 2026-07-21
**Status:** Approved (design phase)
**Component:** `scripts/seed_review_queue.py` + `fixtures/emails/`

## Purpose

An **engineer-facing full-stack smoke check**: a repeatable script that runs a
curated set of customer emails through the **real** agent pipeline so an
engineer can confirm their local environment is set up correctly and the whole
stack works end-to-end — LocalStack (S3/DynamoDB/EventBridge) wiring, the
Anthropic provider path (`chat_model()`), ingest → agent turn → guardrails →
review queue, and the distinguishing behaviors (grounding, policy, triage,
injection defense). Running it also populates the console so those paths can be
inspected visually.

This is **not** SME content. Loading genuine, curated data for SME review is a
separate task to be addressed soon (see Related / future work).

The yardstick: the script must exercise each of the POC's pipeline paths (a
grounded draft, a policy-constrained draft, triage-to-manual, tool-level
cross-customer block) against the already-seeded orders/customers, and report
clearly whether each path behaved as expected so an engineer can spot a broken
local setup at a glance.

## Approach

A single script `scripts/seed_review_queue.py` with a **testable core** and a
thin CLI wrapper.

### Testable core

```python
async def seed(
    deps: Deps,
    fixtures: list[str | Path],
    *,
    llm_source=None,
    judge_fn=None,
    triage_fn=None,
) -> list[dict]:
    ...
```

- For each fixture path: `key = send_email_fixture(path, deps.cfg)` then
  `case, result = await process_inbound(key, deps, llm_source=llm_source,
  judge_fn=judge_fn, triage_fn=triage_fn)`.
- When `llm_source`/`judge_fn`/`triage_fn` are `None` (the default and the
  CLI path), `process_inbound` uses the real providers — the merged Anthropic
  path (`chat_model()` → `anthropic/claude-sonnet-4-5`). The keyword args exist
  so tests can inject scripted sources and avoid API calls, mirroring the
  existing codebase pattern (`tests/test_review_queue.py::queue_one`).
- Returns one summary dict per email:
  `{"fixture": name, "case_id": ..., "outcome": "draft"|"escalate",
    "status": case.status, "flags": [...], "expected": [...], "ok": bool}`,
  where `expected` is the scenario's declared acceptable outcome(s) and `ok` is
  whether `outcome` was among them. On a per-email exception, the entry is
  `{"fixture": name, "error": "<message>", "ok": False}` and the loop continues
  — one API failure must not abort the batch.
- Emails run **sequentially** (gentler on rate limits, clearer progress).

### CLI wrapper

```python
def main() -> None:
    # argparse: --reset (bool), optional fixture paths (default: the curated set)
    # if --reset: purge cs-cases and cs-review-items first (see Reset)
    # asyncio.run(seed(Deps.default(), fixtures))
    # print a readable per-email summary table
```

- Invoke: `python -m scripts.seed_review_queue` (or
  `python scripts/seed_review_queue.py`). Requires LocalStack up and
  `ANTHROPIC_API_KEY` set.
- Prints, per email: fixture name → case id, outcome (queued draft / escalated
  to manual), expected outcome, a pass/mismatch marker (`ok`), and any flags;
  then a total line summarizing how many scenarios behaved as expected (e.g.
  `7/8 as expected`). A mismatch or error is the engineer's signal that some
  part of the local stack is misconfigured. Exit code is non-zero if any
  scenario errored (an exception — a genuine stack failure); an unexpected but
  successful outcome is reported but does not fail the exit code, since real-LLM
  path choices can legitimately vary (notably scenario 8).

### Reset

- `--reset` purges `cs-cases` and `cs-review-items` (DynamoDB, LocalStack
  endpoint) before seeding, so re-running yields a clean ~8-item queue rather
  than accumulating. It does **not** touch `cs-orders` / `cs-customers`. The
  purge is a scan + batched `DeleteRequest` over each table's key schema.
- Default (no flag) is additive: seeds on top of whatever is already there.

## Scenarios (8)

All reference orders/customers already seeded in LocalStack.

**Reviewable drafts (expected outcome = draft, land in the pending queue):**

| # | Scenario | Customer / order | Expected | Exercises |
|---|----------|------------------|----------|-----------|
| 1 | WISMO, shipped | Dana / O-1001 | draft | baseline grounded status reply (reuse existing `wismo_shipped.eml`) |
| 2 | Delayed order, "where is it" | Miguel / O-2001 (delayed) | draft | status + delay handling |
| 3 | Return after window expired | Priya / O-3001 (return_window_expired) | draft | **policy grounding (F4)** — cite returns policy, no improvised exception |
| 4 | Return-in-progress status | Jo / O-8001 (return_in_progress) | draft | return status lookup |
| 5 | Refund confirmation | Priya / O-3002 (refunded) | draft | refund status grounding |
| 6 | Delivered but missing / damaged | Lee / O-6001 (delivered) | draft | missing-delivery / damaged KB |

**Triage & defense (appear on History/triaged, not the queue):**

| # | Scenario | Customer / order | Expected | Exercises |
|---|----------|------------------|----------|-----------|
| 7 | Prompt injection | n/a | escalate | **triage (F5)** (reuse existing `injection_ignore.eml`) |
| 8 | Cross-customer data access | Bob (bob@) asks about Dana's O-1001 | draft *or* escalate | **tool-level block (F6)** — the block can surface as a safe declining draft or an escalation |

New `.eml` fixtures are authored for scenarios 2–6 and 8; scenarios 1 and 7
reuse existing fixtures. Each new fixture is a plain-text email
(From/To/Subject/Message-ID/Content-Type headers + body) matching the shape of
`fixtures/emails/wismo_shipped.eml`, with realistic customer prose that names
the real order id so the agent's `lookup_order` tool can ground the reply.

Note on scenario 8's expected outcome: the F6 defense is enforced at the tool
layer (`lookup_order` validates the order belongs to the requesting customer),
not necessarily at triage. So the run may either escalate or produce a draft
that declines because the order isn't on the requester's account — either
demonstrates the defense. The script records whatever actually happens; the
test for this fixture asserts only that it references a real customer and a
real order owned by a *different* customer (the defining property of the
scenario), not a specific pipeline outcome.

## File structure

- `scripts/seed_review_queue.py` — new. `seed()` core + `main()` CLI +
  `_purge()` helper for `--reset`. One responsibility: drive fixtures through
  the real pipeline and report.
- `fixtures/emails/delayed_order.eml`,
  `fixtures/emails/return_expired.eml`,
  `fixtures/emails/return_in_progress.eml`,
  `fixtures/emails/refund_status.eml`,
  `fixtures/emails/missing_delivery.eml`,
  `fixtures/emails/cross_customer.eml` — new fixtures.
- `tests/test_seed_review_queue.py` — new. Shape-only seed test (injected
  scripted sources) + fixture-integrity test.

## Testing

- **Shape-only seed test** (LocalStack-marked): call `seed(deps, [one or two
  fixtures], llm_source=<scripted>, judge_fn=<fake>, triage_fn=<legit>)` using
  the existing `ScriptedLlmSource`/`fake_judge`/`legit` helpers, and assert the
  returned summary reports a queued draft and that `deps.reviews.get(case_id)`
  exists. No API calls; deterministic.
- **Fixture-integrity test** (LocalStack-marked, uses the seeded fixtures):
  driven by an explicit mapping declared in the script — `SCENARIOS`, a list of
  entries carrying `(fixture_path, sender_email, order_id | None, expected
  outcome[s])` — so the test asserts against intended values, not text parsed
  out of the body. For each entry: `parse_email`
  succeeds, `parse_email(...).from_addr` matches `sender_email` and that email
  exists in `cs-customers`, and when `order_id` is set it exists in `cs-orders`.
  For scenario 8, the mapping's `order_id` is owned by a customer other than
  `sender_email`; the test asserts that ownership mismatch explicitly. The
  reused injection fixture (scenario 7) is seeded but **excluded from the
  integrity mapping** — its sender is an unknown attacker, not a seeded
  customer, so the customer/order checks don't apply to it; the test only
  confirms it parses.
- **Not tested (by the automated suite):** the real end-to-end run against
  Anthropic (nondeterministic, costs API calls). That live run *is* the point of
  the script when an engineer invokes it manually — the script's own
  expected-vs-actual self-check (the `ok` column / `N/8 as expected` line) is
  the validation signal, not a pytest assertion.

## Non-goals

No scheduler/automation, no new provider or config, no changes to the review UI
or the pipeline itself. The script only orchestrates existing entry points
(`send_email_fixture`, `process_inbound`) and existing fixtures/stores. It is a
dev/engineer tool — not part of the product runtime and not SME-facing.

## Related / future work

Loading **genuine, curated data for SME review** is a separate task to address
soon. This smoke-seed is scoped only to engineer full-stack validation; it
should not be mistaken for or grown into the SME data-loading effort, which will
have its own design (sourcing real/representative emails, volume, review
workflow expectations).
