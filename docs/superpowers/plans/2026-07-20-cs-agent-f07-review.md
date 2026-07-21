# F7 — Review Queue & UI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Drafts land in a review queue with guardrail flags; a reviewer works the queue in a minimal web UI (queue list, three-pane detail, approve / edit / reject actions).

**Architecture:** `step_queue` writes a `ReviewItem` (draft + citations + report + trace + callback token) and emits a `ReviewQueued` EventBridge event; `process_inbound` ends at `pending_review`. The FastAPI app reads stores directly and POSTs decisions to `process_decision` (v1 here: record + close/manual; F8 adds the redraft loop, F9 real sending). The `callback_token` is carried now so F10's durable wait slots in without schema change.

**Tech Stack:** FastAPI, Jinja2 templates, htmx (CDN, progressive enhancement over plain form POSTs), fastapi TestClient.

**Job story (PRD §2, F7):** When a reviewer processes the queue, risky drafts are flagged and sorted for attention, so the riskiest items get the most scrutiny.

**Depends on:** F3, F4, F5 (report, citations, escalate routing exist).

## Global Constraints

- Python 3.11 (managed by mise); venv at `.venv`; install with `uv pip install -e ".[dev]"`.
- Package layout: src-layout, package `csagent` under `src/csagent/`; tests under `tests/`.
- Models: pydantic v2 `BaseModel`; timestamps ISO-8601 UTC.
- AWS (local): LocalStack at `http://localhost:4566`; LocalStack clients via `csagent.config.aws_client(service)`; Bedrock (real dev account) via `csagent.config.bedrock_client()`.
- Resource names: tables `cs-cases`, `cs-review-items`, `cs-customers`, `cs-orders`; buckets `cs-inbound-emails`, `cs-outbound-archive`; bus `cs-events`.
- Bedrock model IDs from `Config` (defaults per F1).
- Gamelan session logs at `./sessions/{case_id}.jsonl`.
- Tests: pytest + pytest-asyncio; markers `localstack` and `bedrock`; default run excludes `bedrock`.
- DynamoDB storage pattern: queryable keys + full model JSON in a `data` attribute.
- Commits: conventional commits.
- Durable-execution SDK integration happens ONLY in plan F10. No auth on the review UI (single-reviewer POC; documented production gap, PRD §7).

---

### Task 1: ReviewItem model, store, and queue step

**Files:**
- Modify: `src/csagent/models.py` (append)
- Modify: `src/csagent/stores/dynamo.py` (append `ReviewItemStore`)
- Modify: `src/csagent/deps.py` (add `reviews: ReviewItemStore`)
- Modify: `src/csagent/workflow/orchestrator.py` (add `step_queue`; wire into `process_inbound`)
- Test: `tests/test_review_queue.py`

**Interfaces:**
- Consumes: `AgentResult`, `GuardrailReport`, `Citation`, `CaseStore`.
- Produces:
  - Models: `ReviewDecision = Literal["approve", "edit", "reject"]`; `ReviewItem(case_id, draft_body, citations, guardrail_report, tool_trace, flags, callback_token, status, decision, edited_body, reviewer_notes, created_at, decided_at)` with `status: Literal["pending_review", "decided"]`.
  - `ReviewItemStore` with `.put(item)`, `.get(case_id) -> ReviewItem | None` (latest per case — one active item per case; a redraft overwrites), `.list_pending() -> list[ReviewItem]` (oldest first), `.record_decision(case_id, decision: ReviewDecision, edited_body: str | None, notes: str | None) -> ReviewItem`.
  - `derive_flags(result: AgentResult) -> list[str]` — failed check names plus triage flags.
  - `step_queue(case: Case, result: AgentResult, deps: Deps) -> ReviewItem` — writes the item, sets case `pending_review`, emits `ReviewQueued` on bus `cs-events` with detail `{"case_id": ...}`.
  - `process_inbound` now ends with `step_queue` for draft outcomes and returns `(case, result)` unchanged in shape.

- [ ] **Step 1: Write the failing test**

`tests/test_review_queue.py`:

```python
import pytest

from csagent.deps import Deps
from csagent.ingress.simulator import send_email_fixture
from csagent.models import TriageAnnotation
from csagent.workflow.orchestrator import process_inbound
from tests.support import ScriptedLlmSource, text_part, tool_call_part
from tests.test_agent_turn import fake_judge

pytestmark = pytest.mark.localstack

PAD = " Extra reviewer context to satisfy the length rule, kept quite boring."


def legit(subject, body):
    return TriageAnnotation(category="legit", confidence=0.99, language="en")


@pytest.fixture
def deps(localstack, tmp_path):
    from csagent.stores.fixtures import seed_all
    seed_all(localstack)
    d = Deps.default()
    d.cfg.sessions_dir = str(tmp_path)
    from tests.test_agent_turn import StubRetriever
    d.retriever = StubRetriever()
    return d


async def queue_one(deps):
    key = send_email_fixture("fixtures/emails/wismo_shipped.eml")
    llm = ScriptedLlmSource(script=[
        [tool_call_part("c1", "lookup_order", {"order_id": "O-1001"})],
        [text_part("Sorry about the wait. Your table is in transit near Denver [1]." + PAD * 3)],
    ])
    return await process_inbound(key, deps, llm_source=llm, judge_fn=fake_judge, triage_fn=legit)


async def test_draft_is_queued_with_flags_and_token(deps):
    case, result = await queue_one(deps)
    assert deps.cases.get(case.case_id).status == "pending_review"
    item = deps.reviews.get(case.case_id)
    assert item is not None and item.status == "pending_review"
    assert item.draft_body == result.draft_body
    assert item.callback_token
    assert item.flags == []                       # clean draft, clean report


async def test_failed_checks_become_flags(deps):
    from csagent.models import AgentResult, GuardrailCheckResult, GuardrailReport
    from csagent.workflow.orchestrator import derive_flags
    result = AgentResult(
        outcome="draft", draft_body="x",
        guardrail_report=GuardrailReport(
            results=[GuardrailCheckResult(name="groundedness", passed=False)],
            needs_attention=True),
        triage=TriageAnnotation(category="legit", confidence=1.0, flags=["pii:credit_card"]),
    )
    assert derive_flags(result) == ["groundedness", "pii:credit_card"]


async def test_list_pending_oldest_first(deps):
    c1, _ = await queue_one(deps)
    c2, _ = await queue_one(deps)
    pending_ids = [i.case_id for i in deps.reviews.list_pending()]
    assert pending_ids.index(c1.case_id) < pending_ids.index(c2.case_id)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_review_queue.py -v`
Expected: FAIL — `Deps` has no `reviews`.

- [ ] **Step 3: Append the model to models.py**

```python
ReviewDecision = Literal["approve", "edit", "reject"]


class ReviewItem(BaseModel):
    case_id: str
    draft_body: str
    citations: list[Citation] = Field(default_factory=list)
    guardrail_report: GuardrailReport = Field(default_factory=GuardrailReport)
    tool_trace: list[dict] = Field(default_factory=list)
    flags: list[str] = Field(default_factory=list)
    callback_token: str
    status: Literal["pending_review", "decided"] = "pending_review"
    decision: ReviewDecision | None = None
    edited_body: str | None = None
    reviewer_notes: str | None = None
    created_at: str = Field(default_factory=now_iso)
    decided_at: str | None = None
```

- [ ] **Step 4: Append ReviewItemStore to stores/dynamo.py**

```python
from csagent.models import ReviewDecision, ReviewItem  # extend imports


class ReviewItemStore:
    def __init__(self, cfg: Config | None = None):
        self._cfg = cfg or Config()
        self._ddb = aws_client("dynamodb", self._cfg)

    def put(self, item: ReviewItem) -> None:
        self._ddb.put_item(
            TableName="cs-review-items",
            Item={"case_id": {"S": item.case_id}, "status": {"S": item.status},
                  "created_at": {"S": item.created_at}, "data": {"S": item.model_dump_json()}},
        )

    def get(self, case_id: str) -> ReviewItem | None:
        resp = self._ddb.get_item(TableName="cs-review-items", Key={"case_id": {"S": case_id}})
        return ReviewItem.model_validate_json(resp["Item"]["data"]["S"]) if "Item" in resp else None

    def list_pending(self) -> list[ReviewItem]:
        resp = self._ddb.scan(
            TableName="cs-review-items",
            FilterExpression="#s = :p",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":p": {"S": "pending_review"}},
        )
        items = [ReviewItem.model_validate_json(i["data"]["S"]) for i in resp.get("Items", [])]
        return sorted(items, key=lambda i: i.created_at)

    def record_decision(self, case_id: str, decision: ReviewDecision,
                        edited_body: str | None, notes: str | None) -> ReviewItem:
        item = self.get(case_id)
        if item is None:
            raise KeyError(case_id)
        item.status = "decided"
        item.decision = decision
        item.edited_body = edited_body
        item.reviewer_notes = notes
        item.decided_at = now_iso()
        self.put(item)
        return item
```

Add `reviews: ReviewItemStore` to `Deps` and `Deps.default()` (`reviews=ReviewItemStore(cfg)`).

- [ ] **Step 5: Add step_queue and derive_flags to orchestrator.py**

```python
import json
import uuid  # already imported

from csagent.models import ReviewItem  # extend imports


def derive_flags(result: AgentResult) -> list[str]:
    flags = [r.name for r in result.guardrail_report.results if not r.passed]
    if result.triage:
        flags += result.triage.flags
    return flags


def step_queue(case: Case, result: AgentResult, deps: Deps) -> ReviewItem:
    """Workflow step 3 (PRD §4): queue the draft for human review."""
    item = ReviewItem(
        case_id=case.case_id, draft_body=result.draft_body or "",
        citations=result.citations, guardrail_report=result.guardrail_report,
        tool_trace=result.tool_trace, flags=derive_flags(result),
        callback_token=uuid.uuid4().hex,
    )
    deps.reviews.put(item)
    deps.cases.set_status(case.case_id, "pending_review")
    aws_client("events", deps.cfg).put_events(Entries=[{
        "EventBusName": deps.cfg.event_bus, "Source": "csagent.workflow",
        "DetailType": "ReviewQueued", "Detail": json.dumps({"case_id": case.case_id}),
    }])
    return item
```

In `process_inbound`, after the escalate branch:

```python
    step_queue(case, result, deps)
    return case, result
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `pytest tests/test_review_queue.py tests/test_orchestrator_agent_step.py -v`
Expected: PASS. Note `test_orchestrator_agent_step.py` asserts on status — update its assertion to `pending_review` (was `processing`-era behavior).

- [ ] **Step 7: Commit**

```bash
git add src/csagent tests/
git commit -m "feat: review queue step with guardrail flags and callback token"
```

---

### Task 2: process_decision v1

**Files:**
- Modify: `src/csagent/workflow/orchestrator.py`
- Test: `tests/test_process_decision.py`

**Interfaces:**
- Consumes: `ReviewItemStore.record_decision`, `CaseStore.set_status`.
- Produces: `async process_decision(case_id: str, decision: ReviewDecision, deps: Deps, edited_body: str | None = None, notes: str | None = None, callback_token: str | None = None, **agent_kwargs) -> Case` — validates the token when provided (mismatch → `ValueError`), records the decision, then routes: `approve`/`edit` → case `closed` (v1 placeholder; F9 sends first); `reject` → case `manual` (v1 placeholder; F8 redrafts). `agent_kwargs` (`llm_source`, `judge_fn`) pass through to the redraft turn in F8. The signature is final as of this task — F8/F9 change only the routing bodies.

- [ ] **Step 1: Write the failing test**

`tests/test_process_decision.py`:

```python
import pytest

from csagent.workflow.orchestrator import process_decision
from tests.test_review_queue import deps, legit, queue_one  # reuse fixtures

pytestmark = pytest.mark.localstack


async def test_approve_closes_case(deps):
    case, _ = await queue_one(deps)
    updated = await process_decision(case.case_id, "approve", deps)
    assert updated.status == "closed"
    item = deps.reviews.get(case.case_id)
    assert item.status == "decided" and item.decision == "approve"


async def test_edit_records_edited_body(deps):
    case, _ = await queue_one(deps)
    await process_decision(case.case_id, "edit", deps, edited_body="Better text.")
    assert deps.reviews.get(case.case_id).edited_body == "Better text."


async def test_bad_callback_token_rejected(deps):
    case, _ = await queue_one(deps)
    with pytest.raises(ValueError):
        await process_decision(case.case_id, "approve", deps, callback_token="wrong")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_process_decision.py -v`
Expected: FAIL — `ImportError: process_decision`

- [ ] **Step 3: Implement process_decision**

```python
from csagent.models import ReviewDecision  # extend imports


async def process_decision(case_id: str, decision: ReviewDecision, deps: Deps,
                           edited_body: str | None = None, notes: str | None = None,
                           callback_token: str | None = None, **agent_kwargs) -> Case:
    """Decision pipeline (PRD §4 step 5). v1: approve/edit close, reject →
    manual. F8 replaces the reject branch with the redraft loop; F9 replaces
    the close branch with send+archive. F10 turns this into the durable-wait
    callback handler."""
    item = deps.reviews.get(case_id)
    if item is None:
        raise KeyError(case_id)
    if callback_token is not None and callback_token != item.callback_token:
        raise ValueError("callback token mismatch")
    deps.reviews.record_decision(case_id, decision, edited_body, notes)
    if decision in ("approve", "edit"):
        deps.cases.set_status(case_id, "closed")   # F9: send + archive first
    else:
        deps.cases.set_status(case_id, "manual")   # F8: redraft loop instead
    return deps.cases.get(case_id)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_process_decision.py -v`
Expected: 3 PASS

- [ ] **Step 5: Commit**

```bash
git add src/csagent/workflow/orchestrator.py tests/test_process_decision.py
git commit -m "feat: process_decision v1 (record, close/manual routing)"
```

---

### Task 3: Review web app

**Files:**
- Modify: `pyproject.toml` (add to `dependencies`: `fastapi>=0.111`, `uvicorn>=0.30`, `jinja2>=3.1`, `python-multipart>=0.0.9`)
- Create: `src/csagent/review_ui/__init__.py` (empty)
- Create: `src/csagent/review_ui/app.py`
- Create: `src/csagent/review_ui/templates/base.html`, `queue.html`, `detail.html`
- Test: `tests/test_review_ui.py`

**Interfaces:**
- Consumes: `Deps`, `ReviewItemStore`, `CaseStore`, `process_decision`.
- Produces: FastAPI app factory `create_app(deps: Deps | None = None) -> FastAPI` with routes: `GET /` (queue), `GET /case/{case_id}` (detail), `POST /case/{case_id}/decision` (form fields `decision`, `edited_body`, `notes`, `callback_token`; redirects to `/`). Run with `uvicorn csagent.review_ui.app:app --reload`. F9 adds `GET /history`.

- [ ] **Step 1: Write the failing test**

`tests/test_review_ui.py`:

```python
import pytest
from fastapi.testclient import TestClient

from csagent.review_ui.app import create_app
from tests.test_review_queue import deps, legit, queue_one

pytestmark = pytest.mark.localstack


@pytest.fixture
def client(deps):
    return TestClient(create_app(deps)), deps


async def test_queue_lists_pending_with_flags(client):
    tc, deps = client
    case, _ = await queue_one(deps)
    page = tc.get("/").text
    assert case.case_id in page
    assert "Where is my order O-1001?" in page


async def test_detail_shows_three_panes(client):
    tc, deps = client
    case, result = await queue_one(deps)
    page = tc.get(f"/case/{case.case_id}").text
    assert "hasn't arrived" in page            # original email pane
    assert "Denver" in page                    # draft pane
    assert "groundedness" in page              # guardrail report pane
    assert "lookup_order" in page              # tool trace


async def test_post_decision_approves_and_redirects(client):
    tc, deps = client
    case, _ = await queue_one(deps)
    item = deps.reviews.get(case.case_id)
    resp = tc.post(f"/case/{case.case_id}/decision",
                   data={"decision": "approve", "edited_body": "", "notes": "",
                         "callback_token": item.callback_token},
                   follow_redirects=False)
    assert resp.status_code == 303
    assert deps.cases.get(case.case_id).status == "closed"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv pip install -e ".[dev]" && pytest tests/test_review_ui.py -v`
Expected: FAIL — module not found.

- [ ] **Step 3: Write app.py**

```python
from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from csagent.config import aws_client
from csagent.deps import Deps
from csagent.ingress.parser import parse_email
from csagent.workflow.orchestrator import process_decision

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def create_app(deps: Deps | None = None) -> FastAPI:
    deps = deps or Deps.default()
    app = FastAPI(title="Aurelia Home — Review Console")

    @app.get("/")
    def queue(request: Request):
        items = deps.reviews.list_pending()
        cases = {i.case_id: deps.cases.get(i.case_id) for i in items}
        return TEMPLATES.TemplateResponse(request, "queue.html", {"items": items, "cases": cases})

    @app.get("/case/{case_id}")
    def detail(request: Request, case_id: str):
        case = deps.cases.get(case_id)
        item = deps.reviews.get(case_id)
        raw = aws_client("s3", deps.cfg).get_object(
            Bucket=deps.cfg.inbound_bucket, Key=case.raw_email_ref)["Body"].read()
        email = parse_email(raw)
        return TEMPLATES.TemplateResponse(
            request, "detail.html", {"case": case, "item": item, "email": email})

    @app.post("/case/{case_id}/decision")
    async def decide(case_id: str, decision: str = Form(...), edited_body: str = Form(""),
                     notes: str = Form(""), callback_token: str = Form(...)):
        await process_decision(case_id, decision, deps,
                               edited_body=edited_body or None, notes=notes or None,
                               callback_token=callback_token)
        return RedirectResponse("/", status_code=303)

    return app


app = create_app()
```

- [ ] **Step 4: Write the templates**

`base.html`:

```html
<!doctype html>
<html>
<head>
  <title>Aurelia Home — Review Console</title>
  <script src="https://unpkg.com/htmx.org@2.0.4"></script>
  <style>
    body { font-family: system-ui, sans-serif; margin: 2rem; max-width: 70rem; }
    .flag { background: #fde2e2; color: #8a1f1f; padding: 0.1rem 0.5rem;
            border-radius: 0.6rem; font-size: 0.8rem; margin-left: 0.3rem; }
    .pane { border: 1px solid #ddd; border-radius: 0.5rem; padding: 1rem; margin: 1rem 0; }
    .passed { color: #1a7f37; } .failed { color: #b91c1c; font-weight: 600; }
    textarea { width: 100%; min-height: 10rem; }
    table { border-collapse: collapse; width: 100%; }
    td, th { text-align: left; padding: 0.4rem 0.8rem; border-bottom: 1px solid #eee; }
  </style>
</head>
<body>
  <h1><a href="/" style="text-decoration:none">Aurelia Home — Review Console</a></h1>
  {% block content %}{% endblock %}
</body>
</html>
```

`queue.html`:

```html
{% extends "base.html" %}
{% block content %}
<h2>Pending review ({{ items|length }})</h2>
<table>
  <tr><th>Case</th><th>Subject</th><th>From</th><th>Queued</th><th>Flags</th></tr>
  {% for item in items %}
  {% set case = cases[item.case_id] %}
  <tr>
    <td><a href="/case/{{ item.case_id }}">{{ item.case_id }}</a></td>
    <td>{{ case.subject }}</td>
    <td>{{ case.customer_email }}</td>
    <td>{{ item.created_at[:19] }}</td>
    <td>{% for f in item.flags %}<span class="flag">{{ f }}</span>{% endfor %}
        {% if item.guardrail_report.needs_attention %}<span class="flag">needs_attention</span>{% endif %}</td>
  </tr>
  {% endfor %}
</table>
{% endblock %}
```

`detail.html`:

```html
{% extends "base.html" %}
{% block content %}
<h2>{{ case.case_id }} — {{ case.subject }}</h2>

<div class="pane">
  <h3>Customer email ({{ case.customer_email }})</h3>
  <pre style="white-space: pre-wrap">{{ email.body }}</pre>
</div>

<div class="pane">
  <h3>Draft (turn {{ case.turn_count }})</h3>
  <pre style="white-space: pre-wrap">{{ item.draft_body }}</pre>
  <h4>Citations</h4>
  <ul>{% for c in item.citations %}
    <li><b>{{ c.marker }}</b> <code>{{ c.source_id }}</code>
      <details><summary>evidence</summary><pre style="white-space: pre-wrap">{{ c.snippet }}</pre></details></li>
  {% endfor %}</ul>
</div>

<div class="pane">
  <h3>Guardrail report {% if item.guardrail_report.needs_attention %}<span class="flag">needs_attention</span>{% endif %}</h3>
  <table>{% for r in item.guardrail_report.results %}
    <tr><td>{{ r.name }}</td>
        <td class="{{ 'passed' if r.passed else 'failed' }}">{{ 'pass' if r.passed else 'FAIL' }}</td>
        <td>{{ r.score if r.score is not none else '' }}</td><td>{{ r.details }}</td></tr>
  {% endfor %}</table>
  <h4>Tool trace</h4>
  <table>{% for t in item.tool_trace %}
    <tr><td>{{ t.tool }}</td><td><code>{{ t.args }}</code></td><td>{{ t.result_summary }}</td></tr>
  {% endfor %}</table>
</div>

<div class="pane">
  <h3>Decision</h3>
  <form method="post" action="/case/{{ case.case_id }}/decision">
    <input type="hidden" name="callback_token" value="{{ item.callback_token }}">
    <p><label><input type="radio" name="decision" value="approve" checked> Approve as-is</label><br>
       <label><input type="radio" name="decision" value="edit"> Edit &amp; approve</label><br>
       <label><input type="radio" name="decision" value="reject"> Reject with notes (agent redrafts)</label></p>
    <p><b>Edited body</b> (used only with Edit &amp; approve):<br>
       <textarea name="edited_body">{{ item.draft_body }}</textarea></p>
    <p><b>Notes to the agent</b> (used only with Reject):<br>
       <textarea name="notes" style="min-height:4rem"></textarea></p>
    <button type="submit">Submit decision</button>
  </form>
</div>
{% endblock %}
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `pytest tests/test_review_ui.py -v`
Expected: 3 PASS

- [ ] **Step 6: Manual smoke**

```bash
uvicorn csagent.review_ui.app:app --reload
```

Queue a case (F2 Task 6 smoke commands), open http://localhost:8000, click through queue → detail → approve.

- [ ] **Step 7: Commit**

```bash
git add pyproject.toml src/csagent/review_ui tests/test_review_ui.py
git commit -m "feat: review console (queue, detail, decision form)"
```
