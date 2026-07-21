# Review Console Redesign Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Restyle the reviewer console with Pico.css and surface the draft/guardrail/grounding data that today's templates drop or under-render, so SMEs validating the POC can judge risk at a glance and record decisions cleanly.

**Architecture:** Keep the existing FastAPI + Jinja server-rendered app. Add a pure `presenters.py` helper module (registered as Jinja filters) so display logic is unit-testable without the app; vendor Pico.css + htmx locally under a `static/` dir served by `StaticFiles`; move badge markup into `_macros.html`. Add one optional `triage` field to `ReviewItem`. Client-side vanilla JS handles the decision-form field reveal and a live draft→edit diff; a shared `diff.js` also renders the draft→sent diff on the history page.

**Tech Stack:** Python 3.11, FastAPI, Jinja2, Pico.css v2 (vendored), htmx 2.0.4 (vendored), pytest (+ `localstack` marker for integration tests), uv.

## Global Constraints

- Python 3.11; dependencies managed with `uv` (no new Python packages — Pico/htmx are vendored static files, not pip installs).
- No build step / bundler. Static assets are plain files served as-is.
- Integration tests that touch stores require a running LocalStack and carry `pytestmark = pytest.mark.localstack`. Pure unit tests (e.g. presenters) must NOT carry that marker.
- The decision POST contract is fixed: form action `/case/{case_id}/decision`, fields `decision` (`approve|edit|reject`), `edited_body`, `notes`, `callback_token`. Do not rename or drop these.
- Existing tests in `tests/test_review_ui.py` must keep passing unchanged.
- Every commit message ends with the trailer line:
  `Claude-Session: https://claude.ai/code/session_01GFAvdTcp68AHF4Mdmnw5MN`
- Run tests from the repo root with the venv active (`source .venv/bin/activate`).

---

### Task 1: Presentation helpers (`presenters.py`)

Pure functions mapping model data to display strings. No I/O, no rendering — unit-testable in isolation. Registered as Jinja filters in Task 3.

**Files:**
- Create: `src/csagent/review_ui/presenters.py`
- Test: `tests/test_review_presenters.py`

**Interfaces:**
- Consumes: `csagent.models.ReviewItem`, `GuardrailReport`, `GuardrailCheckResult`.
- Produces (used by templates via filters in later tasks):
  - `risk_level(item: ReviewItem) -> str` → `"high" | "medium" | "low"`
  - `guardrail_summary(item: ReviewItem) -> str` → e.g. `"2 failed"`, `"all pass"`, `"—"`
  - `format_edit_distance(value: float | None) -> str` → e.g. `"23%"`, `"—"`
  - `format_tool_args(args: dict) -> str` → e.g. `"order_id=O-1001"`, `"—"`
  - `format_relative_time(iso: str, now: datetime | None = None) -> str` → e.g. `"2m ago"`

- [ ] **Step 1: Write the failing tests**

Create `tests/test_review_presenters.py`:

```python
from datetime import datetime, timezone

from csagent.models import GuardrailCheckResult, GuardrailReport, ReviewItem
from csagent.review_ui import presenters


def _item(**kw):
    base = dict(case_id="C-1", draft_body="d", callback_token="t")
    base.update(kw)
    return ReviewItem(**base)


def test_risk_level_low_when_clean():
    assert presenters.risk_level(_item()) == "low"


def test_risk_level_medium_on_needs_attention_only():
    item = _item(guardrail_report=GuardrailReport(
        results=[GuardrailCheckResult(name="g", passed=False)], needs_attention=True))
    assert presenters.risk_level(item) == "medium"


def test_risk_level_high_on_attention_plus_flag():
    item = _item(flags=["pii:credit_card"], guardrail_report=GuardrailReport(
        results=[GuardrailCheckResult(name="g", passed=False)], needs_attention=True))
    assert presenters.risk_level(item) == "high"


def test_guardrail_summary_counts_failures():
    item = _item(guardrail_report=GuardrailReport(results=[
        GuardrailCheckResult(name="a", passed=True),
        GuardrailCheckResult(name="b", passed=False)]))
    assert presenters.guardrail_summary(item) == "1 failed"


def test_guardrail_summary_all_pass():
    item = _item(guardrail_report=GuardrailReport(
        results=[GuardrailCheckResult(name="a", passed=True)]))
    assert presenters.guardrail_summary(item) == "all pass"


def test_guardrail_summary_empty():
    assert presenters.guardrail_summary(_item()) == "—"


def test_format_edit_distance():
    assert presenters.format_edit_distance(0.234) == "23%"
    assert presenters.format_edit_distance(None) == "—"


def test_format_tool_args():
    assert presenters.format_tool_args({"order_id": "O-1001"}) == "order_id=O-1001"
    assert presenters.format_tool_args({}) == "—"


def test_format_relative_time():
    now = datetime(2026, 7, 21, 12, 0, tzinfo=timezone.utc)
    assert presenters.format_relative_time("2026-07-21T11:58:00+00:00", now=now) == "2m ago"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_review_presenters.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'csagent.review_ui.presenters'`

- [ ] **Step 3: Write the implementation**

Create `src/csagent/review_ui/presenters.py`:

```python
"""Pure presentation helpers for the review console. No I/O and no template
rendering — each function maps model data to a display-ready value. Kept in
their own module (rather than inline in templates or ``app.py``) so they are
unit-testable without spinning up FastAPI, and registered as Jinja filters in
``review_ui.app``."""

from datetime import datetime, timezone

from csagent.models import ReviewItem


def _failed_count(item: ReviewItem) -> int:
    return sum(1 for r in item.guardrail_report.results if not r.passed)


def risk_level(item: ReviewItem) -> str:
    """High/medium/low risk badge level for a pending draft, from its guardrail
    verdict and reviewer flags. ``needs_attention`` alone is medium; combined
    with two or more total signals (failed checks + flags) it escalates to
    high. A clean report with no flags is low."""
    signals = _failed_count(item) + len(item.flags)
    if item.guardrail_report.needs_attention and signals >= 2:
        return "high"
    if item.guardrail_report.needs_attention or signals >= 1:
        return "medium"
    return "low"


def guardrail_summary(item: ReviewItem) -> str:
    """One-cell summary of the guardrail report: ``"N failed"`` when any check
    failed, ``"all pass"`` when every check passed, ``"—"`` when no checks ran."""
    if not item.guardrail_report.results:
        return "—"
    failed = _failed_count(item)
    return f"{failed} failed" if failed else "all pass"


def format_edit_distance(value: float | None) -> str:
    """Normalized edit distance (0..1) as a whole-percent string, or ``"—"``
    when unset (e.g. a plain approve before send has filled it in)."""
    if value is None:
        return "—"
    return f"{round(value * 100)}%"


def format_tool_args(args: dict) -> str:
    """Tool-call args as compact ``"k=v, k=v"`` text instead of a raw Python
    dict repr, so the tool trace scans cleanly."""
    if not args:
        return "—"
    return ", ".join(f"{k}={v}" for k, v in args.items())


def format_relative_time(iso: str, now: datetime | None = None) -> str:
    """An ISO-8601 timestamp as a short relative string (``"just now"``,
    ``"2m ago"``, ``"3h ago"``, ``"4d ago"``) falling back to the calendar
    date for anything older than a week. ``now`` is injectable for testing."""
    ts = datetime.fromisoformat(iso)
    now = now or datetime.now(timezone.utc)
    secs = (now - ts).total_seconds()
    if secs < 60:
        return "just now"
    minutes = int(secs // 60)
    if minutes < 60:
        return f"{minutes}m ago"
    hours = minutes // 60
    if hours < 24:
        return f"{hours}h ago"
    days = hours // 24
    if days < 7:
        return f"{days}d ago"
    return ts.strftime("%Y-%m-%d")
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_review_presenters.py -v`
Expected: PASS (10 passed)

- [ ] **Step 5: Commit**

```bash
git add src/csagent/review_ui/presenters.py tests/test_review_presenters.py
git commit -m "feat(review-ui): pure presentation helpers for risk/guardrail/format

Claude-Session: https://claude.ai/code/session_01GFAvdTcp68AHF4Mdmnw5MN"
```

---

### Task 2: Persist triage on `ReviewItem`

Surface triage (category/confidence) to the reviewer by carrying it from `AgentResult` onto the queued `ReviewItem`. One field, one construction site (the durable path reuses `step_queue`).

**Files:**
- Modify: `src/csagent/models.py` (add field to `ReviewItem`, ~line 190)
- Modify: `src/csagent/workflow/orchestrator.py` (`step_queue`, ~line 67)
- Test: `tests/test_review_queue.py` (add one test)

**Interfaces:**
- Consumes: `csagent.models.TriageAnnotation`, `AgentResult.triage`.
- Produces: `ReviewItem.triage: TriageAnnotation | None` (read by templates in Tasks 4–5).

- [ ] **Step 1: Write the failing test**

Add to `tests/test_review_queue.py` (it already imports `queue_one`, `deps`, `TriageAnnotation`, and carries `pytestmark = pytest.mark.localstack`):

```python
async def test_review_item_carries_triage(deps):
    case, _ = await queue_one(deps)
    item = deps.reviews.get(case.case_id)
    assert item.triage is not None
    assert item.triage.category == "legit"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_review_queue.py::test_review_item_carries_triage -v`
Expected: FAIL — `AttributeError: 'ReviewItem' object has no attribute 'triage'` (or `assert None is not None`)

- [ ] **Step 3: Add the field to `ReviewItem`**

In `src/csagent/models.py`, inside `class ReviewItem`, add the field after `tool_trace` (keep it beside the other agent-turn payload fields):

```python
    tool_trace: list[dict] = Field(default_factory=list)
    triage: TriageAnnotation | None = None
    flags: list[str] = Field(default_factory=list)
```

(`TriageAnnotation` is already defined earlier in this module, so no import change is needed.)

- [ ] **Step 4: Copy triage in `step_queue`**

In `src/csagent/workflow/orchestrator.py`, in `step_queue`, add `triage=result.triage` to the `ReviewItem(...)` call:

```python
    item = ReviewItem(
        case_id=case.case_id, draft_body=result.draft_body or "",
        citations=result.citations, guardrail_report=result.guardrail_report,
        tool_trace=result.tool_trace, triage=result.triage,
        flags=derive_flags(result),
        callback_token=uuid.uuid4().hex,
    )
```

- [ ] **Step 5: Run the test to verify it passes**

Run: `pytest tests/test_review_queue.py -v`
Expected: PASS (all queue tests, including the new one)

- [ ] **Step 6: Commit**

```bash
git add src/csagent/models.py src/csagent/workflow/orchestrator.py tests/test_review_queue.py
git commit -m "feat(review-ui): persist triage annotation on ReviewItem

Claude-Session: https://claude.ai/code/session_01GFAvdTcp68AHF4Mdmnw5MN"
```

---

### Task 3: Vendor assets, Pico base layout, macros, filter registration

Lay the styling foundation: vendored Pico/htmx served from `/static`, a custom risk-vocabulary stylesheet, a shared macros file, the new `base.html`, and the presenter filters wired into the Jinja environment. Page templates are redesigned in later tasks; here the goal is that the app boots, serves static assets, and existing tests still pass under the new base.

**Files:**
- Create: `src/csagent/review_ui/static/pico.min.css` (downloaded)
- Create: `src/csagent/review_ui/static/htmx.min.js` (downloaded)
- Create: `src/csagent/review_ui/static/console.css`
- Create: `src/csagent/review_ui/templates/_macros.html`
- Modify: `src/csagent/review_ui/templates/base.html` (full rewrite)
- Modify: `src/csagent/review_ui/app.py` (mount StaticFiles, register filters)
- Test: `tests/test_review_ui.py` (add static-served test)

**Interfaces:**
- Consumes: `csagent.review_ui.presenters` (Task 1).
- Produces: Jinja filters `risk_level`, `guardrail_summary`, `edit_distance`, `tool_args`, `reltime`; macros `badge`, `risk_badge`, `guardrail_badge`, `source_badge`, `decision_badge`, `flag_chips`, `triage_chip` in `_macros.html`; CSS classes `badge badge-{high,medium,low,pass,fail,kb,tool,approve,edit,reject}`, `chip`, `meta-row`, `diff`, `diff-add`, `diff-del`.

- [ ] **Step 1: Download vendored assets**

Run:
```bash
mkdir -p src/csagent/review_ui/static
curl -fsSL https://cdn.jsdelivr.net/npm/@picocss/pico@2/css/pico.min.css \
  -o src/csagent/review_ui/static/pico.min.css
curl -fsSL https://unpkg.com/htmx.org@2.0.4/dist/htmx.min.js \
  -o src/csagent/review_ui/static/htmx.min.js
wc -c src/csagent/review_ui/static/pico.min.css src/csagent/review_ui/static/htmx.min.js
```
Expected: both files non-empty (Pico ~80KB+, htmx ~40KB+). If `curl` fails (no network), retry once; if still failing, stop and report — the task can't proceed without the assets.

- [ ] **Step 2: Write the custom stylesheet**

Create `src/csagent/review_ui/static/console.css`:

```css
/* Risk vocabulary layered on top of Pico: badges, chips, meta row, diffs. */
.badge {
  display: inline-block; padding: 0.1rem 0.5rem; border-radius: 1rem;
  font-size: 0.72rem; font-weight: 600; line-height: 1.5; white-space: nowrap;
}
.badge-high    { background: #fde2e2; color: #8a1f1f; }
.badge-medium  { background: #fef3c7; color: #92400e; }
.badge-low     { background: #e6f4ea; color: #1a7f37; }
.badge-pass    { background: #e6f4ea; color: #1a7f37; }
.badge-fail    { background: #fde2e2; color: #8a1f1f; }
.badge-kb      { background: #e0e7ff; color: #3730a3; }
.badge-tool    { background: #f3e8ff; color: #6b21a8; }
.badge-approve { background: #e6f4ea; color: #1a7f37; }
.badge-edit    { background: #fef3c7; color: #92400e; }
.badge-reject  { background: #fde2e2; color: #8a1f1f; }
.chip {
  display: inline-block; padding: 0.05rem 0.45rem; margin: 0 0.15rem 0.15rem 0;
  border-radius: 0.4rem; background: var(--pico-secondary-background);
  color: var(--pico-secondary-inverse); font-size: 0.72rem;
}
.meta-row { display: flex; flex-wrap: wrap; gap: 0.6rem; align-items: center; margin: 0.5rem 0 1.2rem; }
.diff { font-family: var(--pico-font-family-monospace); white-space: pre-wrap; font-size: 0.85rem; }
.diff-add { background: #e6f4ea; }
.diff-del { background: #fde2e2; text-decoration: line-through; }
pre { white-space: pre-wrap; word-break: break-word; }
```

- [ ] **Step 3: Write the macros file**

Create `src/csagent/review_ui/templates/_macros.html`:

```html
{% macro badge(text, kind) -%}
<span class="badge badge-{{ kind }}">{{ text }}</span>
{%- endmacro %}

{% macro risk_badge(item) -%}
{% set lvl = item|risk_level %}{{ badge(lvl, lvl) }}
{%- endmacro %}

{% macro guardrail_badge(item) -%}
{% set s = item|guardrail_summary %}
{% if s == 'all pass' %}{{ badge(s, 'pass') }}
{% elif s == '—' %}<span class="chip">—</span>
{% else %}{{ badge(s, 'fail') }}{% endif %}
{%- endmacro %}

{% macro source_badge(source_type) -%}
{% if source_type == 'kb' %}{{ badge('KB', 'kb') }}{% else %}{{ badge('tool', 'tool') }}{% endif %}
{%- endmacro %}

{% macro decision_badge(decision) -%}
{% if decision %}{{ badge(decision, decision) }}{% else %}<span class="chip">—</span>{% endif %}
{%- endmacro %}

{% macro flag_chips(flags) -%}
{% for f in flags %}<span class="chip">{{ f }}</span>{% endfor %}
{%- endmacro %}

{% macro triage_chip(triage) -%}
{% if triage %}<span class="chip">{{ triage.category }} · {{ (triage.confidence * 100)|round|int }}%</span>{% endif %}
{%- endmacro %}
```

- [ ] **Step 4: Rewrite `base.html`**

Replace the entire contents of `src/csagent/review_ui/templates/base.html`:

```html
<!doctype html>
<html lang="en" data-theme="light">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Aurelia Home — Review Console</title>
  <link rel="stylesheet" href="/static/pico.min.css">
  <link rel="stylesheet" href="/static/console.css">
  <script src="/static/htmx.min.js" defer></script>
</head>
<body>
  <header class="container">
    <nav>
      <ul><li><strong><a href="/">Aurelia Home — Review Console</a></strong></li></ul>
      <ul>
        <li><a href="/">Queue</a></li>
        <li><a href="/history">History</a></li>
      </ul>
    </nav>
  </header>
  <main class="container">
    {% block content %}{% endblock %}
  </main>
</body>
</html>
```

- [ ] **Step 5: Mount static and register filters in `app.py`**

In `src/csagent/review_ui/app.py`:

First, extend the imports near the top and register filters right after `TEMPLATES` is defined (~line 20):

```python
from fastapi.staticfiles import StaticFiles

from csagent.review_ui import presenters

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
TEMPLATES.env.filters["risk_level"] = presenters.risk_level
TEMPLATES.env.filters["guardrail_summary"] = presenters.guardrail_summary
TEMPLATES.env.filters["edit_distance"] = presenters.format_edit_distance
TEMPLATES.env.filters["tool_args"] = presenters.format_tool_args
TEMPLATES.env.filters["reltime"] = presenters.format_relative_time
```

Then, inside `create_app`, after `app = FastAPI(...)` is constructed, mount the static dir:

```python
    app = FastAPI(title="Aurelia Home — Review Console")
    app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")
```

- [ ] **Step 6: Write the static-served test**

Add to `tests/test_review_ui.py`:

```python
def test_static_assets_served(client):
    tc, _ = client
    resp = tc.get("/static/pico.min.css")
    assert resp.status_code == 200
    assert len(resp.text) > 1000
```

- [ ] **Step 7: Run the review UI tests**

Run: `pytest tests/test_review_ui.py -v`
Expected: PASS — the four existing tests (they assert on content strings still present) plus `test_static_assets_served`.

- [ ] **Step 8: Commit**

```bash
git add src/csagent/review_ui/static src/csagent/review_ui/templates/base.html \
  src/csagent/review_ui/templates/_macros.html src/csagent/review_ui/app.py tests/test_review_ui.py
git commit -m "feat(review-ui): vendor Pico/htmx, base layout, badge macros, jinja filters

Claude-Session: https://claude.ai/code/session_01GFAvdTcp68AHF4Mdmnw5MN"
```

---

### Task 4: Queue page redesign

Risk badge, guardrail summary, flags, turn, triage chip, relative time, and an empty state.

**Files:**
- Modify: `src/csagent/review_ui/templates/queue.html` (full rewrite)
- Test: `tests/test_review_ui.py` (add queue tests)

**Interfaces:**
- Consumes: filters + macros from Task 3; `ReviewItem.triage` from Task 2; route already passes `items` and `cases` (see `app.py::queue`).

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_review_ui.py`:

```python
async def test_queue_empty_state(client):
    tc, _ = client
    page = tc.get("/").text
    assert "Queue is clear" in page


async def test_queue_shows_risk_and_triage(client):
    tc, deps = client
    await queue_one(deps)
    page = tc.get("/").text
    assert "badge-" in page      # a risk badge rendered
    assert "legit" in page       # triage chip category
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_review_ui.py::test_queue_empty_state tests/test_review_ui.py::test_queue_shows_risk_and_triage -v`
Expected: FAIL — `assert 'Queue is clear' in page` (old template has no empty state / no risk badge markup).

- [ ] **Step 3: Rewrite `queue.html`**

Replace the entire contents of `src/csagent/review_ui/templates/queue.html`:

```html
{% extends "base.html" %}
{% from "_macros.html" import risk_badge, guardrail_badge, flag_chips, triage_chip %}
{% block content %}
<hgroup>
  <h2>Pending review ({{ items|length }})</h2>
  <p>Drafts awaiting a human decision — riskiest details called out per row.</p>
</hgroup>

{% if not items %}
  <article><strong>Queue is clear.</strong> No drafts are waiting for review right now.</article>
{% else %}
<figure>
<table>
  <thead>
    <tr>
      <th>Case</th><th>Subject</th><th>From</th><th>Queued</th>
      <th>Risk</th><th>Guardrails</th><th>Flags</th><th>Turn</th><th>Triage</th>
    </tr>
  </thead>
  <tbody>
  {% for item in items %}
  {% set case = cases[item.case_id] %}
  <tr>
    <td><a href="/case/{{ item.case_id }}">{{ item.case_id }}</a></td>
    <td>{{ case.subject }}</td>
    <td>{{ case.customer_email }}</td>
    <td><span title="{{ item.created_at }}">{{ item.created_at|reltime }}</span></td>
    <td>{{ risk_badge(item) }}</td>
    <td>{{ guardrail_badge(item) }}</td>
    <td>{{ flag_chips(item.flags) }}</td>
    <td>{{ case.turn_count }}</td>
    <td>{{ triage_chip(item.triage) }}</td>
  </tr>
  {% endfor %}
  </tbody>
</table>
</figure>
{% endif %}
{% endblock %}
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/test_review_ui.py -v -k queue`
Expected: PASS — including the original `test_queue_lists_pending_with_flags` (case id + subject still render).

- [ ] **Step 5: Commit**

```bash
git add src/csagent/review_ui/templates/queue.html tests/test_review_ui.py
git commit -m "feat(review-ui): redesign queue with risk badge, guardrail summary, empty state

Claude-Session: https://claude.ai/code/session_01GFAvdTcp68AHF4Mdmnw5MN"
```

---

### Task 5: Detail page redesign (data + layout)

Metadata header, citation source badges, formatted tool args, guardrail badges. The decision-form JS (reveal + live diff) is Task 6; here the form keeps its existing plain-POST behavior but gains the `data-field`/`data-draft` hooks the JS will target, plus the `<script>` include.

**Files:**
- Modify: `src/csagent/review_ui/templates/detail.html` (full rewrite)
- Test: `tests/test_review_ui.py` (add detail tests)

**Interfaces:**
- Consumes: filters + macros from Task 3; route passes `case`, `item`, `email` (see `app.py::detail`); each `item.citations[*]` has `.source_type` (`"kb"|"tool"`), `.marker`, `.source_id`, `.snippet`; each `item.tool_trace[*]` is a dict with `tool`, `args`, `result_summary`.
- Produces: DOM hooks `form[data-draft]`, `[data-field="edit"]`, `[data-field="reject"]`, `textarea[name="edited_body"]`, `[data-diff]`, `<script src="/static/decision.js">` — consumed by Task 6.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_review_ui.py`:

```python
async def test_detail_shows_source_badges_and_meta(client):
    tc, deps = client
    case, _ = await queue_one(deps)
    page = tc.get(f"/case/{case.case_id}").text
    assert "badge-tool" in page or "badge-kb" in page   # citation source badge
    assert "order_id=O-1001" in page                    # formatted tool args
    assert "pending_review" in page                     # status in meta row


async def test_detail_decision_form_has_reveal_and_diff_hooks(client):
    tc, deps = client
    case, _ = await queue_one(deps)
    page = tc.get(f"/case/{case.case_id}").text
    assert 'data-field="edit"' in page
    assert 'data-field="reject"' in page
    assert "data-draft=" in page
    assert "/static/decision.js" in page
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_review_ui.py::test_detail_shows_source_badges_and_meta tests/test_review_ui.py::test_detail_decision_form_has_reveal_and_diff_hooks -v`
Expected: FAIL — `badge-tool`/`data-field` not present in the old template.

- [ ] **Step 3: Rewrite `detail.html`**

Replace the entire contents of `src/csagent/review_ui/templates/detail.html`:

```html
{% extends "base.html" %}
{% from "_macros.html" import risk_badge, guardrail_badge, source_badge, flag_chips, triage_chip, badge %}
{% block content %}
<hgroup>
  <h2>{{ case.case_id }} — {{ case.subject }}</h2>
  <p><a href="/">← back to queue</a></p>
</hgroup>

<div class="meta-row">
  {{ badge(case.status, 'medium') }}
  {{ risk_badge(item) }}
  {{ guardrail_badge(item) }}
  <span>Turn {{ case.turn_count }}</span>
  <span title="{{ item.created_at }}">Queued {{ item.created_at|reltime }}</span>
  {{ triage_chip(item.triage) }}
  {{ flag_chips(item.flags) }}
</div>

<article>
  <header><strong>Customer email</strong> · {{ case.customer_email }}</header>
  <pre>{{ email.body }}</pre>
</article>

<article>
  <header><strong>Draft</strong> · turn {{ case.turn_count }}</header>
  <pre>{{ item.draft_body }}</pre>
  <h4>Citations</h4>
  {% if item.citations %}
  <ul>{% for c in item.citations %}
    <li>{{ source_badge(c.source_type) }} <strong>{{ c.marker }}</strong>
      <code>{{ c.source_id }}</code>
      <details><summary>evidence</summary><pre>{{ c.snippet }}</pre></details></li>
  {% endfor %}</ul>
  {% else %}<p><em>No citations.</em></p>{% endif %}
</article>

<article>
  <header><strong>Guardrail report</strong>
    {% if item.guardrail_report.needs_attention %}{{ badge('needs attention', 'fail') }}{% endif %}
  </header>
  <table>
    <thead><tr><th>Check</th><th>Result</th><th>Score</th><th>Details</th></tr></thead>
    <tbody>{% for r in item.guardrail_report.results %}
    <tr>
      <td>{{ r.name }}</td>
      <td>{% if r.passed %}{{ badge('pass', 'pass') }}{% else %}{{ badge('FAIL', 'fail') }}{% endif %}</td>
      <td>{{ r.score if r.score is not none else '' }}</td>
      <td>{{ r.details }}</td>
    </tr>
    {% endfor %}</tbody>
  </table>
  <h4>Tool trace</h4>
  {% if item.tool_trace %}
  <table>
    <thead><tr><th>Tool</th><th>Args</th><th>Result</th></tr></thead>
    <tbody>{% for t in item.tool_trace %}
    <tr><td>{{ t.tool }}</td><td><code>{{ t.args|tool_args }}</code></td><td>{{ t.result_summary }}</td></tr>
    {% endfor %}</tbody>
  </table>
  {% else %}<p><em>No tool calls.</em></p>{% endif %}
</article>

<article>
  <header><strong>Decision</strong></header>
  <form method="post" action="/case/{{ case.case_id }}/decision" data-draft="{{ item.draft_body }}">
    <input type="hidden" name="callback_token" value="{{ item.callback_token }}">
    <fieldset>
      <label><input type="radio" name="decision" value="approve" checked> Approve as-is</label>
      <label><input type="radio" name="decision" value="edit"> Edit &amp; approve</label>
      <label><input type="radio" name="decision" value="reject"> Reject with notes (agent redrafts)</label>
    </fieldset>
    <div data-field="edit" hidden>
      <label>Edited body
        <textarea name="edited_body" rows="10">{{ item.draft_body }}</textarea>
      </label>
      <details><summary>Diff vs. original draft</summary><div class="diff" data-diff></div></details>
    </div>
    <div data-field="reject" hidden>
      <label>Notes to the agent
        <textarea name="notes" rows="4"></textarea>
      </label>
    </div>
    <button type="submit">Submit decision</button>
  </form>
</article>
<script src="/static/decision.js" defer></script>
{% endblock %}
```

Note: `edited_body` still defaults to the draft body and always POSTs, so the backend's "use `edited_body` only when decision is edit" logic is unchanged — the reveal is cosmetic.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/test_review_ui.py -v -k detail`
Expected: PASS — including the original `test_detail_shows_three_panes` (`hasn`/`arrived`/`Denver`/`groundedness`/`lookup_order` all still render).

- [ ] **Step 5: Commit**

```bash
git add src/csagent/review_ui/templates/detail.html tests/test_review_ui.py
git commit -m "feat(review-ui): redesign detail with meta row, source badges, formatted tool args

Claude-Session: https://claude.ai/code/session_01GFAvdTcp68AHF4Mdmnw5MN"
```

---

### Task 6: Decision-form reveal + live diff JS

Shared client-side line diff (`diff.js`) and the decision-form controller (`decision.js`) that shows only the relevant field per decision and renders a live draft→edit diff.

**Files:**
- Create: `src/csagent/review_ui/static/diff.js`
- Create: `src/csagent/review_ui/static/decision.js`
- Test: `tests/test_review_ui.py` (assert the scripts are served)

**Interfaces:**
- Consumes: DOM hooks produced by Task 5 (`form[data-draft]`, `[data-field]`, `textarea[name="edited_body"]`, `[data-diff]`).
- Produces: global `window.csRenderDiff(originalText, currentText, targetEl)` (also used by Task 7's history page).

- [ ] **Step 1: Write the failing test**

Add to `tests/test_review_ui.py`:

```python
def test_diff_and_decision_scripts_served(client):
    tc, _ = client
    assert tc.get("/static/diff.js").status_code == 200
    assert "csRenderDiff" in tc.get("/static/diff.js").text
    assert tc.get("/static/decision.js").status_code == 200
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_review_ui.py::test_diff_and_decision_scripts_served -v`
Expected: FAIL — 404 (files don't exist yet).

- [ ] **Step 3: Write `diff.js`**

Create `src/csagent/review_ui/static/diff.js`:

```javascript
// Shared line diff for the review console. LCS-based so unchanged lines stay
// aligned; used by the detail page (live edit diff) and the history page
// (original draft -> sent reply).
(function () {
  function lineDiff(a, b) {
    const A = (a || "").split("\n");
    const B = (b || "").split("\n");
    const n = A.length, m = B.length;
    const dp = Array.from({ length: n + 1 }, () => new Array(m + 1).fill(0));
    for (let i = n - 1; i >= 0; i--) {
      for (let j = m - 1; j >= 0; j--) {
        dp[i][j] = A[i] === B[j]
          ? dp[i + 1][j + 1] + 1
          : Math.max(dp[i + 1][j], dp[i][j + 1]);
      }
    }
    const out = [];
    let i = 0, j = 0;
    while (i < n && j < m) {
      if (A[i] === B[j]) { out.push([" ", A[i]]); i++; j++; }
      else if (dp[i + 1][j] >= dp[i][j + 1]) { out.push(["-", A[i]]); i++; }
      else { out.push(["+", B[j]]); j++; }
    }
    while (i < n) out.push(["-", A[i++]]);
    while (j < m) out.push(["+", B[j++]]);
    return out;
  }

  window.csRenderDiff = function (original, current, targetEl) {
    targetEl.innerHTML = "";
    for (const [op, line] of lineDiff(original, current)) {
      const div = document.createElement("div");
      if (op === "+") div.className = "diff-add";
      else if (op === "-") div.className = "diff-del";
      div.textContent = (op === " " ? "  " : op + " ") + line;
      targetEl.appendChild(div);
    }
  };
})();
```

- [ ] **Step 4: Write `decision.js`**

Create `src/csagent/review_ui/static/decision.js`:

```javascript
// Decision-form controller: reveal only the field relevant to the chosen
// decision (edit box for "edit", notes for "reject", nothing for "approve"),
// and render a live diff of the edited body against the original draft.
(function () {
  const form = document.querySelector("form[data-draft]");
  if (!form) return;
  const original = form.dataset.draft;
  const fields = {
    edit: form.querySelector('[data-field="edit"]'),
    reject: form.querySelector('[data-field="reject"]'),
  };
  const editBox = form.querySelector('textarea[name="edited_body"]');
  const diffEl = form.querySelector("[data-diff]");

  function renderDiff() {
    if (diffEl && editBox) window.csRenderDiff(original, editBox.value, diffEl);
  }

  function sync() {
    const choice = form.querySelector('input[name="decision"]:checked').value;
    for (const [name, el] of Object.entries(fields)) {
      if (el) el.hidden = name !== choice;
    }
    if (choice === "edit") renderDiff();
  }

  form.querySelectorAll('input[name="decision"]').forEach(function (r) {
    r.addEventListener("change", sync);
  });
  if (editBox) editBox.addEventListener("input", renderDiff);
  sync();
})();
```

- [ ] **Step 5: Run the test to verify it passes**

Run: `pytest tests/test_review_ui.py::test_diff_and_decision_scripts_served -v`
Expected: PASS

- [ ] **Step 6: Manual smoke check (optional but recommended)**

If LocalStack is up and a case is queued, run `uvicorn csagent.review_ui.app:app` and open a case: selecting "Edit & approve" should reveal the edit box and show a diff that updates as you type; "Reject" should reveal only the notes box; "Approve as-is" hides both. If you can't run it now, the served-script test above is the gating check.

- [ ] **Step 7: Commit**

```bash
git add src/csagent/review_ui/static/diff.js src/csagent/review_ui/static/decision.js tests/test_review_ui.py
git commit -m "feat(review-ui): decision-form field reveal and live draft diff

Claude-Session: https://claude.ai/code/session_01GFAvdTcp68AHF4Mdmnw5MN"
```

---

### Task 7: History page redesign

Decision badge, decided-at timestamp, reviewer notes, edit distance as a percentage, and a collapsed draft→sent diff. Empty state.

**Files:**
- Modify: `src/csagent/review_ui/templates/history.html` (full rewrite)
- Test: `tests/test_review_ui.py` (add history tests)

**Interfaces:**
- Consumes: filters + macros from Task 3; `window.csRenderDiff` from Task 6; route passes `rows` of `{case, item, sent_body}` (see `app.py::history`); `item` fields `decision`, `decided_at`, `reviewer_notes`, `edit_distance`, `draft_body`.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_review_ui.py`:

```python
async def test_history_empty_state(client):
    tc, _ = client
    page = tc.get("/history").text
    assert "No closed cases yet" in page


async def test_history_shows_edit_distance_percent(client):
    tc, deps = client
    case, _ = await queue_one(deps)
    from csagent.workflow.orchestrator import process_decision
    await process_decision(case.case_id, "edit", deps,
                           edited_body="A completely different reply body." + " pad" * 20)
    page = tc.get("/history").text
    assert "edit distance" in page
    assert "%" in page
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_review_ui.py::test_history_empty_state tests/test_review_ui.py::test_history_shows_edit_distance_percent -v`
Expected: FAIL — old template has no empty state and renders edit distance as a raw float.

- [ ] **Step 3: Rewrite `history.html`**

Replace the entire contents of `src/csagent/review_ui/templates/history.html`:

```html
{% extends "base.html" %}
{% from "_macros.html" import decision_badge, badge %}
{% block content %}
<hgroup>
  <h2>Case history</h2>
  <p><a href="/">← back to queue</a></p>
</hgroup>

{% if not rows %}
  <article><strong>No closed cases yet.</strong> Decisions you make will appear here.</article>
{% else %}
{% for row in rows %}
<article>
  <header>
    <strong>{{ row.case.case_id }} — {{ row.case.subject }}</strong>
    {{ badge(row.case.status, 'medium') }}
    {% if row.item %}{{ decision_badge(row.item.decision) }}{% endif %}
    {% if row.item and row.item.decided_at %}
      <span title="{{ row.item.decided_at }}">· {{ row.item.decided_at|reltime }}</span>{% endif %}
  </header>
  <p>
    Turns {{ row.case.turn_count }}
    {% if row.item and row.item.edit_distance is not none %}
      · edit distance {{ row.item.edit_distance|edit_distance }}{% endif %}
  </p>
  {% if row.item and row.item.reviewer_notes %}
    <p><strong>Reviewer notes:</strong> {{ row.item.reviewer_notes }}</p>
  {% endif %}
  {% if row.sent_body %}
    <details>
      <summary>Sent reply</summary>
      <pre>{{ row.sent_body }}</pre>
    </details>
    {% if row.item and row.item.draft_body and row.item.draft_body != row.sent_body %}
    <details data-hist-diff data-original="{{ row.item.draft_body }}" data-sent="{{ row.sent_body }}">
      <summary>Diff: original draft → sent</summary>
      <div class="diff" data-diff></div>
    </details>
    {% endif %}
  {% endif %}
</article>
{% endfor %}
{% endif %}

<script src="/static/diff.js" defer></script>
<script>
  window.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-hist-diff]").forEach(function (el) {
      window.csRenderDiff(el.dataset.original, el.dataset.sent, el.querySelector("[data-diff]"));
    });
  });
</script>
{% endblock %}
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/test_review_ui.py -v -k history`
Expected: PASS — including the original `test_history_shows_closed_case_with_sent_body` (case id, `closed`, `Denver` still render).

- [ ] **Step 5: Run the full review UI + presenter + queue suites**

Run: `pytest tests/test_review_ui.py tests/test_review_presenters.py tests/test_review_queue.py -v`
Expected: PASS (all).

- [ ] **Step 6: Commit**

```bash
git add src/csagent/review_ui/templates/history.html tests/test_review_ui.py
git commit -m "feat(review-ui): redesign history with decision badge, notes, edit %, draft→sent diff

Claude-Session: https://claude.ai/code/session_01GFAvdTcp68AHF4Mdmnw5MN"
```

---

## Self-review notes

- **Spec coverage:** Pico + local vendoring (Task 3); custom risk-vocab layer + macros (Task 3); queue risk badge / guardrail summary / triage chip / empty state, store-order preserved (Task 4); detail meta row / source-type badges / formatted tool args / guardrail badges (Task 5); decision-form reveal + live diff, POST contract unchanged (Task 6); history notes / decided-at / edit-distance percent / draft→sent diff / empty state (Task 7); `ReviewItem.triage` model change (Task 2); presenter unit tests + template tests + triage round-trip via queue test (Tasks 1–7). Risk-sort ordering is intentionally excluded per the spec's Non-goals.
- **Type consistency:** filter names (`risk_level`, `guardrail_summary`, `edit_distance`, `tool_args`, `reltime`) match between `app.py` registration (Task 3) and template usage (Tasks 4–7). `csRenderDiff(original, current, targetEl)` is defined in Task 6 and called with that signature in Tasks 6–7. Macro names match `_macros.html` (Task 3) and their imports.
- **No placeholders:** every code/step block is complete.
