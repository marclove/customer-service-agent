# Review console redesign — design

**Date:** 2026-07-21
**Status:** Approved (design phase)
**Component:** `src/csagent/review_ui/`

## Purpose and yardstick

The review console is the human-in-the-loop control point for the system. The
agent drafts; a human decides. Per the PRD's first product principle, 100% of
outbound mail passes through a human — guardrails *flag*, they never silently
send or suppress. The console exists to **make reviewers faster and drafts
safer, not to remove them** (PRD §2).

The yardstick for every change in this redesign: does it make a reviewer faster,
or a draft safer to approve? If not, it is out of scope for the POC.

This work targets the SME audience validating the POC: give them a clean,
legible interface that makes risk obvious, grounding effortless to check, and
the decision clean to record.

## Motivation — what the current UI drops or under-renders

The current UI (three Jinja templates, all inline-styled in `base.html`, htmx
loaded but effectively unused) works but is thin. Concrete gaps, mapped to the
PRD features they serve:

- **Queue doesn't surface risk at a glance (F7).** The queue shows no
  per-item risk indication, no guardrail summary (how many checks failed), no
  turn count, and no triage category. (The PRD also calls for *sorting* risky
  drafts to the top; that ordering is deliberately deferred — see Non-goals.)
- **Citations don't show `source_type` (F3).** A reviewer can't tell a KB
  passage from a tool result at a glance — the core of "trust but verify in
  seconds."
- **Tool-trace args render as a raw Python dict repr** (`{{ t.args }}`), hard to
  scan.
- **Detail view omits** case status, queued timestamp, and the risk flags
  (flags appear only on the queue, not on the case being decided).
- **History is sparse (F9).** No reviewer notes, no decision timestamp, no diff
  between the original draft and what was sent — only `edit_distance` as a raw
  float.
- **No empty states** for an empty queue or empty history.
- **Triage data isn't persisted for the reviewer.** `TriageAnnotation` lives on
  `AgentResult`, not `ReviewItem`, so category/confidence never reach the UI.

## Approach

**Pico.css v2 + a small custom layer, vendored locally.**

- Vendor `pico.min.css` and `htmx` into `src/csagent/review_ui/static/` and
  mount `StaticFiles` at `/static`. Rationale: the console should work during an
  SME session even without internet; no external dependency at review time.
  (htmx is already loaded from a CDN today; this also removes that dependency.)
- Pico styles semantic HTML directly, so templates stay clean and classless.
- A small custom `<style>` layer (~40 lines) adds the one thing Pico doesn't:
  a **risk vocabulary** — badges/colors for pass/fail, risk level (high/medium/
  low), KB-vs-tool source type, and decision type.
- Reusable Jinja **macros** in `_macros.html` for those badges keep the three
  page templates DRY. This is the main new isolation boundary: a badge macro
  does one thing (render a labeled, color-coded chip), is used by all pages, and
  can change without touching page structure.

### Isolation boundaries

- `_macros.html` — presentation-only badge/chip helpers. Input: a value and a
  kind. Output: styled inline markup. No data access.
- `static/` — vendored third-party assets, served by `StaticFiles`. No logic.
- A small **risk-level helper** (see Queue) — pure function over a
  `ReviewItem` returning a risk level (high/medium/low). Testable in isolation,
  independent of rendering.

## Page designs

### Queue page (`queue.html`) — the reviewer's landing

- **Per-item risk badge:** a pure helper `risk_level(item) -> "high" | "medium"
  | "low"` (from `needs_attention` and the count of failed checks + flags) drives
  a badge so risk is obvious at a glance. Rows render in the store's existing
  order — no reordering (see Non-goals).
- **Columns:** Case · Subject · From · Queued (relative time, absolute on hover)
  · **Risk** (badge) · **Guardrails** ("2 failed" red / "all pass" green) ·
  Flags (chips) · Turn · Triage (category chip).
- **Empty state:** a "Queue is clear" card instead of an empty table.
- Header nav with pending count and a History link.

### Detail page (`detail.html`) — where the decision happens

- **Metadata header:** status badge, risk flags (currently absent here), queued
  time, turn count, triage.
- **Customer email pane:** subject + body.
- **Draft pane:** citations render with a **source-type badge** (KB passage vs
  tool result) — closes the F3 gap. Marker, source id, and evidence snippet as
  today.
- **Guardrail report:** `needs_attention` banner, per-check pass/FAIL badges,
  scores, details.
- **Tool trace:** args rendered as formatted key/value rows, not a raw dict repr;
  result summary preserved.
- **Decision form:** choosing approve / edit / reject **reveals only the relevant
  field** (edit box for edit, notes for reject, nothing for approve). Editing
  shows a **live draft→edit diff** beneath the box. Both are **client-side
  vanilla JS** — no new server route, instant, robust; htmx stays available for
  future needs. The hidden `callback_token` field, form action, and POST field
  names (`decision`, `edited_body`, `notes`, `callback_token`) are unchanged, so
  the existing decision contract and `review_ui.app` logic are untouched.

### History page (`history.html`) — the audit trail

- Card per closed case: header (case id, subject, status badge + **decision
  badge**, decided-at timestamp), **reviewer notes** (shown on reject), **edit
  distance formatted as a percentage** (not raw `0.23`), and for sent cases a
  collapsed **draft→sent diff** plus the sent body.
- **Empty state** when there are no closed cases.

## Model change

Add one field to `ReviewItem` (`src/csagent/models.py`):

```python
triage: TriageAnnotation | None = None
```

Set `triage=result.triage` at the single `ReviewItem` construction site,
`workflow/orchestrator.py::step_queue` — the durable path (`durable.py::
queue_activity`) reuses `step_queue`, so no separate change is needed there.
Additive and optional — no store migration (the DynamoDB store round-trips whole
models via `model_dump_json()`/`model_validate_json()`, and the field defaults to
`None`).

## Data flow (unchanged except triage)

Ingest → agent turn produces `AgentResult` (already carries citations, guardrail
report, tool trace, triage) → `step_queue` builds a `ReviewItem` (now also
copying `triage`) → review UI reads `ReviewItem` + parent `Case` (+ re-parsed
inbound email from S3) → reviewer POSTs a decision → durable resume or
`process_decision` (unchanged). The redesign changes only how existing data is
rendered, plus persisting `triage`.

## Error / edge handling

- **Empty queue / empty history:** friendly empty-state cards (specified above).
- **Missing optional data:** `triage`, `reviewer_notes`, `edit_distance`,
  `outbound_ref` may be absent; templates guard each and omit the corresponding
  UI rather than rendering blanks or erroring (matches today's `if row.item`
  guards).
- **Decision POST contract preserved:** field names, token, and redirect
  behavior unchanged, so stale-token / durability handling in `review_ui.app`
  keeps working as-is.

## Testing

Existing four tests (`tests/test_review_ui.py`) assert on rendered content
strings (`groundedness`, `lookup_order`, `Denver`, `closed`, case ids) —
restyling preserves those. New/updated tests:

- `risk_level`: unit tests for the level thresholds (needs_attention → high;
  failed-check/flag counts → medium/low).
- Detail: source-type badge present for a KB citation and a tool citation.
- Queue: empty-queue state renders the "queue is clear" card.
- History: reviewer notes shown on a reject; edit distance rendered as a
  percentage; draft→sent diff present for a sent case.
- Queue + detail: triage chip renders when `ReviewItem.triage` is set.
- Model: `ReviewItem` round-trips `triage` through the store.

## Non-goals (POC)

**Queue risk-sort ordering (F7)** — deferred by decision; the queue shows a
per-item risk badge but keeps store order. Also out: authentication, queue
pagination, real-time/live-updating queue, server-side search, and mobile-first
layouts. These don't serve the "faster reviewer / safer draft" yardstick for the
POC.

## Files touched

- `src/csagent/review_ui/templates/base.html` — Pico link, custom risk-vocab
  style layer, nav.
- `src/csagent/review_ui/templates/_macros.html` — new; badge/chip macros.
- `src/csagent/review_ui/templates/queue.html`, `detail.html`, `history.html` —
  redesigned per above.
- `src/csagent/review_ui/static/` — new; vendored `pico.min.css`, `htmx.min.js`,
  and the decision-form/diff JS.
- `src/csagent/review_ui/app.py` — mount `StaticFiles`; add the `risk_level`
  helper (as a template filter or small sibling module).
- `src/csagent/models.py` — add `ReviewItem.triage`.
- `src/csagent/workflow/orchestrator.py` — copy `triage` into the `ReviewItem`
  in `step_queue` (the durable path reuses it, so no `durable.py` change).
- `tests/test_review_ui.py` (+ possibly a small helper test module) — new tests.
