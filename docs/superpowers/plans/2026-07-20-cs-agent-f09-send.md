# F9 — Send & Audit Trail Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Approve (or edit-and-approve) sends the reply via SES (LocalStack), archives the outbound message to S3, records edit distance, and the case history page shows the full decision trail.

**Architecture:** `egress/sender.py` owns SES + archive. `process_decision`'s approve/edit branch becomes: send → archive → record `edit_distance` on the `ReviewItem` and `outbound_ref` on the `Case` → close. Edit distance uses `difflib.SequenceMatcher` (1 − ratio) — no new dependency; it's the PRD §10 reviewer-effort proxy.

**Tech Stack:** LocalStack SES, S3, difflib.

**Job story (PRD §2, F9):** When a reviewer approves a draft, the reply is sent and archived with the full decision trail, so there is an audit record for every outbound message.

**Depends on:** F7, F8.

## Global Constraints

- Python 3.11 (managed by mise); venv at `.venv`; install with `uv pip install -e ".[dev]"`.
- Package layout: src-layout, package `csagent` under `src/csagent/`; tests under `tests/`.
- Models: pydantic v2 `BaseModel`; timestamps ISO-8601 UTC.
- AWS (local): LocalStack at `http://localhost:4566`; clients via `csagent.config.aws_client` / `csagent.config.bedrock_client`.
- Resource names: tables `cs-cases`, `cs-review-items`, `cs-customers`, `cs-orders`; buckets `cs-inbound-emails`, `cs-outbound-archive`; bus `cs-events`; sender address `Config.support_addr` (`support@aureliahome.example`).
- Gamelan session logs at `./sessions/{case_id}.jsonl`.
- Tests: pytest + pytest-asyncio; markers `localstack` and `bedrock`; default run excludes `bedrock`.
- Commits: conventional commits.
- Durable-execution SDK integration happens ONLY in plan F10.

---

### Task 1: Sender, archive, and edit distance

**Files:**
- Create: `src/csagent/egress/__init__.py` (empty)
- Create: `src/csagent/egress/sender.py`
- Test: `tests/test_sender.py`

**Interfaces:**
- Consumes: `Config`, `aws_client`, `Case`.
- Produces:
  - `ensure_sender_identity(cfg) -> None` — idempotent `ses.verify_email_identity` for `cfg.support_addr` (LocalStack auto-verifies).
  - `send_reply(case: Case, body: str, cfg: Config) -> str` — SES `send_email` (source `cfg.support_addr`, to `case.customer_email`, subject `f"Re: {case.subject}"`), returns the SES `MessageId`.
  - `archive_outbound(case: Case, body: str, message_id: str, cfg: Config) -> str` — puts JSON `{case_id, to, subject, body, ses_message_id, sent_at}` at `outbound/{case_id}/{sent_at}.json` in `cs-outbound-archive`, returns the key.
  - `edit_distance(original: str, edited: str) -> float` — `1 - SequenceMatcher.ratio()`, rounded to 3 places; `0.0` for identical, safe on empty strings.

- [ ] **Step 1: Write the failing test**

`tests/test_sender.py`:

```python
import json

import pytest

from csagent.config import aws_client
from csagent.egress.sender import archive_outbound, edit_distance, ensure_sender_identity, send_reply
from csagent.models import Case

pytestmark = pytest.mark.localstack


def make_case():
    import uuid
    return Case(case_id=f"C-{uuid.uuid4().hex[:8]}", customer_email="dana@example.com",
                subject="Where is my order O-1001?", raw_email_ref="inbound/x.eml")


def test_send_and_archive_roundtrip(localstack):
    ensure_sender_identity(localstack)
    case = make_case()
    message_id = send_reply(case, "Your table is on the way.", localstack)
    assert message_id
    key = archive_outbound(case, "Your table is on the way.", message_id, localstack)
    obj = aws_client("s3").get_object(Bucket="cs-outbound-archive", Key=key)
    record = json.loads(obj["Body"].read())
    assert record["to"] == "dana@example.com"
    assert record["subject"] == "Re: Where is my order O-1001?"
    assert record["ses_message_id"] == message_id


def test_edit_distance():
    assert edit_distance("same text", "same text") == 0.0
    assert edit_distance("", "") == 0.0
    d = edit_distance("The quick brown fox.", "The slow brown fox.")
    assert 0.0 < d < 0.5
    assert edit_distance("abc", "xyz") > 0.9
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_sender.py -v`
Expected: FAIL — module not found.

- [ ] **Step 3: Write sender.py**

```python
import json
from difflib import SequenceMatcher

from csagent.config import Config, aws_client
from csagent.models import Case, now_iso


def ensure_sender_identity(cfg: Config) -> None:
    ses = aws_client("ses", cfg)
    verified = ses.list_identities(IdentityType="EmailAddress")["Identities"]
    if cfg.support_addr not in verified:
        ses.verify_email_identity(EmailAddress=cfg.support_addr)


def send_reply(case: Case, body: str, cfg: Config) -> str:
    ensure_sender_identity(cfg)
    resp = aws_client("ses", cfg).send_email(
        Source=cfg.support_addr,
        Destination={"ToAddresses": [case.customer_email]},
        Message={"Subject": {"Data": f"Re: {case.subject}"},
                 "Body": {"Text": {"Data": body}}},
    )
    return resp["MessageId"]


def archive_outbound(case: Case, body: str, message_id: str, cfg: Config) -> str:
    sent_at = now_iso()
    key = f"outbound/{case.case_id}/{sent_at}.json"
    aws_client("s3", cfg).put_object(
        Bucket=cfg.outbound_bucket, Key=key,
        Body=json.dumps({"case_id": case.case_id, "to": case.customer_email,
                         "subject": f"Re: {case.subject}", "body": body,
                         "ses_message_id": message_id, "sent_at": sent_at}),
    )
    return key


def edit_distance(original: str, edited: str) -> float:
    if not original and not edited:
        return 0.0
    return round(1 - SequenceMatcher(None, original, edited).ratio(), 3)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_sender.py -v`
Expected: 2 PASS

- [ ] **Step 5: Commit**

```bash
git add src/csagent/egress tests/test_sender.py
git commit -m "feat: SES send, outbound archive, edit distance"
```

---

### Task 2: Wire send into the approve/edit branch

**Files:**
- Modify: `src/csagent/models.py` (`Case.outbound_ref: str | None = None`; `ReviewItem.edit_distance: float | None = None`)
- Modify: `src/csagent/workflow/orchestrator.py`
- Test: `tests/test_send_on_approve.py`

**Interfaces:**
- Consumes: Task 1 functions, `process_decision` (F8 shape).
- Produces: approve/edit branch = `step_send(case, item, deps) -> str` (workflow step 5, PRD §4): chooses `item.edited_body or item.draft_body`, sends, archives, stamps `ReviewItem.edit_distance` (0.0 for approve; `edit_distance(draft, edited)` for edit), stamps `Case.outbound_ref` with the archive key, sets status `closed`.

- [ ] **Step 1: Write the failing test**

`tests/test_send_on_approve.py`:

```python
import json

import pytest

from csagent.config import aws_client
from csagent.workflow.orchestrator import process_decision
from tests.test_review_queue import deps, legit, queue_one

pytestmark = pytest.mark.localstack


async def test_approve_sends_and_archives(deps):
    case, result = await queue_one(deps)
    updated = await process_decision(case.case_id, "approve", deps)
    assert updated.status == "closed"
    assert updated.outbound_ref.startswith(f"outbound/{case.case_id}/")
    record = json.loads(aws_client("s3").get_object(
        Bucket="cs-outbound-archive", Key=updated.outbound_ref)["Body"].read())
    assert record["body"] == result.draft_body
    assert deps.reviews.get(case.case_id).edit_distance == 0.0


async def test_edit_sends_edited_body_and_records_distance(deps):
    case, result = await queue_one(deps)
    edited = result.draft_body.replace("Denver", "the Denver hub")
    updated = await process_decision(case.case_id, "edit", deps, edited_body=edited)
    record = json.loads(aws_client("s3").get_object(
        Bucket="cs-outbound-archive", Key=updated.outbound_ref)["Body"].read())
    assert record["body"] == edited
    d = deps.reviews.get(case.case_id).edit_distance
    assert d is not None and 0.0 < d < 0.2
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_send_on_approve.py -v`
Expected: FAIL — `Case` has no `outbound_ref`.

- [ ] **Step 3: Implement**

Add the two model fields. In `orchestrator.py`:

```python
from csagent.egress.sender import archive_outbound, edit_distance, send_reply


def step_send(case: Case, item: ReviewItem, deps: Deps) -> str:
    """Workflow step 5 (PRD §4): send the approved reply and archive it."""
    body = item.edited_body if (item.decision == "edit" and item.edited_body) else item.draft_body
    message_id = send_reply(case, body, deps.cfg)
    key = archive_outbound(case, body, message_id, deps.cfg)
    item.edit_distance = edit_distance(item.draft_body, body)
    deps.reviews.put(item)
    case.outbound_ref = key
    case.status = "closed"
    case.updated_at = now_iso()
    deps.cases.put(case)
    return key
```

(Import `now_iso` from `csagent.models`.) Replace the approve/edit branch in `process_decision`:

```python
    if decision in ("approve", "edit"):
        item = deps.reviews.get(case_id)           # re-read: decision recorded
        case = deps.cases.get(case_id)
        step_send(case, item, deps)
        return deps.cases.get(case_id)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_send_on_approve.py tests/test_process_decision.py tests/test_review_ui.py -v`
Expected: all PASS (F7's tests still hold — approve still ends `closed`).

- [ ] **Step 5: Commit**

```bash
git add src/csagent tests/test_send_on_approve.py
git commit -m "feat: approve/edit sends via SES, archives, records edit distance"
```

---

### Task 3: Case history page

**Files:**
- Modify: `src/csagent/stores/dynamo.py` (add `CaseStore.list_terminal()`)
- Modify: `src/csagent/review_ui/app.py` (add `GET /history`)
- Create: `src/csagent/review_ui/templates/history.html`
- Test: extend `tests/test_review_ui.py`

**Interfaces:**
- Consumes: `CaseStore`, `ReviewItemStore`, outbound archive.
- Produces: `CaseStore.list_terminal() -> list[Case]` (status `closed` or `manual`, newest `updated_at` first); `GET /history` rendering case id, subject, status, decision, edit distance, and the sent body (from the archive) for closed cases.

- [ ] **Step 1: Write the failing test (extend tests/test_review_ui.py)**

```python
async def test_history_shows_closed_case_with_sent_body(client):
    tc, deps = client
    case, result = await queue_one(deps)
    from csagent.workflow.orchestrator import process_decision
    await process_decision(case.case_id, "approve", deps)
    page = tc.get("/history").text
    assert case.case_id in page
    assert "closed" in page
    assert "Denver" in page          # sent body rendered
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_review_ui.py -v`
Expected: new test FAILS — 404 on /history.

- [ ] **Step 3: Implement**

`CaseStore.list_terminal`:

```python
    def list_terminal(self) -> list[Case]:
        resp = self._ddb.scan(
            TableName=self._table,
            FilterExpression="#s IN (:c, :m)",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":c": {"S": "closed"}, ":m": {"S": "manual"}},
        )
        cases = [Case.model_validate_json(i["data"]["S"]) for i in resp.get("Items", [])]
        return sorted(cases, key=lambda c: c.updated_at, reverse=True)
```

Route in `create_app`:

```python
    @app.get("/history")
    def history(request: Request):
        import json as _json
        rows = []
        for case in deps.cases.list_terminal():
            item = deps.reviews.get(case.case_id)
            sent_body = None
            if case.outbound_ref:
                obj = aws_client("s3", deps.cfg).get_object(
                    Bucket=deps.cfg.outbound_bucket, Key=case.outbound_ref)
                sent_body = _json.loads(obj["Body"].read())["body"]
            rows.append({"case": case, "item": item, "sent_body": sent_body})
        return TEMPLATES.TemplateResponse(request, "history.html", {"rows": rows})
```

`history.html`:

```html
{% extends "base.html" %}
{% block content %}
<h2>Case history</h2>
<p><a href="/">← back to queue</a></p>
{% for row in rows %}
<div class="pane">
  <h3>{{ row.case.case_id }} — {{ row.case.subject }}
    <span class="flag">{{ row.case.status }}</span></h3>
  <p>Decision: {{ row.item.decision if row.item else "—" }}
     {% if row.item and row.item.edit_distance is not none %}
       · edit distance {{ row.item.edit_distance }}{% endif %}
     · turns {{ row.case.turn_count }}</p>
  {% if row.sent_body %}<pre style="white-space: pre-wrap">{{ row.sent_body }}</pre>{% endif %}
</div>
{% endfor %}
{% endblock %}
```

Add a nav link in `queue.html` under the heading: `<p><a href="/history">Case history →</a></p>`

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_review_ui.py -v`
Expected: all PASS

- [ ] **Step 5: Full pipeline demo by hand**

```bash
docker compose up -d localstack && python -m csagent.bootstrap && python -m csagent.stores.fixtures
KEY=$(python -m csagent.ingress.simulator fixtures/emails/wismo_shipped.eml)
python -c "
import asyncio
from csagent.deps import Deps
from csagent.workflow.orchestrator import process_inbound
asyncio.run(process_inbound('$KEY', Deps.default()))
"   # real Bedrock draft
uvicorn csagent.review_ui.app:app --reload
```

Open the UI → review → approve → check /history shows the sent reply.

- [ ] **Step 6: Commit**

```bash
git add src/csagent tests/test_review_ui.py
git commit -m "feat: case history page with decision trail"
```
