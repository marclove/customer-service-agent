# F1 — Ingest Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When a customer email arrives (fixture dropped by the ingress simulator), the system creates a `Case` and begins processing — project scaffold, LocalStack infra, models, parser, and the first orchestrator step.

**Architecture:** src-layout Python package `csagent`. An ingress simulator CLI puts a raw `.eml` into S3 (LocalStack) and emits an EventBridge event, mimicking an SES inbound receipt rule. `process_inbound` (plain async function; wrapped by the durable SDK only in F10) reads the email from S3, parses it, and persists a `Case` to DynamoDB.

**Tech Stack:** Python 3.11, pydantic v2, boto3, LocalStack (docker-compose), pytest + pytest-asyncio.

**Job story (PRD §2, F1):** When a customer email arrives in the CS inbox, the system creates a case and starts processing automatically, so no inquiry is lost or forgotten.

## Global Constraints

- Python 3.11 (managed by mise); venv at `.venv`; install with `uv pip install -e ".[dev]"`.
- Package layout: src-layout, package `csagent` under `src/csagent/`; tests under `tests/`.
- Models: pydantic v2 `BaseModel` for all data types; timestamps are ISO-8601 UTC strings (`datetime.now(timezone.utc).isoformat()`).
- AWS (local): LocalStack at `http://localhost:4566`; region `us-east-1`; credentials `test`/`test`. All boto3 clients for LocalStack services come from `csagent.config.aws_client(service)`; Bedrock clients (real dev account, never LocalStack) come from `csagent.config.bedrock_client()`. Never construct boto3 clients directly elsewhere.
- Resource names: DynamoDB tables `cs-cases`, `cs-review-items`, `cs-customers`, `cs-orders`; S3 buckets `cs-inbound-emails`, `cs-outbound-archive`; EventBridge bus `cs-events`.
- Bedrock model IDs from `Config`: `bedrock_model_id` default `us.anthropic.claude-sonnet-4-5-20250929-v1:0`, `embed_model_id` default `amazon.titan-embed-text-v2:0`.
- Gamelan session event logs persist to `./sessions/{case_id}.jsonl` (git-ignored).
- Tests: pytest + pytest-asyncio (`asyncio_mode = "auto"`). Tests needing LocalStack are marked `@pytest.mark.localstack`; tests calling real Bedrock are marked `@pytest.mark.bedrock`. Default run excludes Bedrock tests (`addopts = "-m 'not bedrock'"`).
- DynamoDB storage pattern: each item stores queryable keys plus the full model as a JSON string in a `data` attribute (avoids float/Decimal marshalling issues).
- Commits: conventional commits (`feat:`, `test:`, `chore:`).
- Durable-execution SDK integration happens ONLY in plan F10. Plans F1–F9 use plain orchestrator functions in `src/csagent/workflow/orchestrator.py`.

---

### Task 1: Project scaffold, config, and LocalStack

**Files:**
- Create: `pyproject.toml`
- Create: `docker-compose.yml`
- Create: `src/csagent/__init__.py` (empty)
- Create: `src/csagent/config.py`
- Modify: `.gitignore` (append entries)
- Modify: `mise.toml` (add rust — needed to build the gamelan wheel)
- Test: `tests/test_config.py`

**Interfaces:**
- Consumes: nothing.
- Produces: `Config` dataclass (fields below), `aws_client(service: str, cfg: Config | None = None) -> botocore client`, `bedrock_client(cfg: Config | None = None) -> botocore client`. Every later task imports these from `csagent.config`.

- [ ] **Step 1: Write pyproject.toml**

```toml
[project]
name = "csagent"
version = "0.1.0"
description = "LLM-powered customer service agent POC"
requires-python = ">=3.11"
dependencies = [
    "pydantic>=2.7",
    "boto3>=1.34",
    "gamelan[litellm]>=0.0.10",
]

[project.optional-dependencies]
dev = [
    "pytest>=8.0",
    "pytest-asyncio>=0.23",
    "httpx>=0.27",
]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/csagent"]

[tool.pytest.ini_options]
asyncio_mode = "auto"
testpaths = ["tests"]
addopts = "-m 'not bedrock'"
markers = [
    "localstack: requires LocalStack running on :4566",
    "bedrock: calls real Bedrock in the dev AWS account",
]
```

- [ ] **Step 2: Write docker-compose.yml**

```yaml
services:
  localstack:
    image: localstack/localstack:latest
    ports:
      - "4566:4566"
    environment:
      - SERVICES=s3,dynamodb,events,ses
    volumes:
      - "/var/run/docker.sock:/var/run/docker.sock"
```

- [ ] **Step 3: Append to .gitignore and add rust to mise.toml**

Append to `.gitignore`:

```
sessions/
data/
```

In `mise.toml`, add rust under `[tools]` (gamelan's kernel is Rust/PyO3; PyPI may lack a wheel for this platform, in which case pip builds from sdist and needs cargo):

```toml
[tools]
python = "3.11.15"
uv = "0.11.29"
rust = "latest"
```

- [ ] **Step 4: Write src/csagent/config.py**

```python
import os
from dataclasses import dataclass, field


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


@dataclass
class Config:
    aws_endpoint_url: str = field(default_factory=lambda: _env("AWS_ENDPOINT_URL", "http://localhost:4566"))
    aws_region: str = "us-east-1"
    bedrock_region: str = field(default_factory=lambda: _env("BEDROCK_REGION", "us-east-1"))
    bedrock_model_id: str = field(
        default_factory=lambda: _env("BEDROCK_MODEL_ID", "us.anthropic.claude-sonnet-4-5-20250929-v1:0")
    )
    embed_model_id: str = field(default_factory=lambda: _env("EMBED_MODEL_ID", "amazon.titan-embed-text-v2:0"))
    sessions_dir: str = "./sessions"
    vector_db_path: str = "./data/kb.sqlite3"
    corpus_dir: str = "./corpus"
    inbound_bucket: str = "cs-inbound-emails"
    outbound_bucket: str = "cs-outbound-archive"
    event_bus: str = "cs-events"
    support_addr: str = "support@aureliahome.example"


def aws_client(service: str, cfg: Config | None = None):
    import boto3

    cfg = cfg or Config()
    return boto3.client(
        service,
        region_name=cfg.aws_region,
        endpoint_url=cfg.aws_endpoint_url,
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )


def bedrock_client(cfg: Config | None = None):
    import boto3

    cfg = cfg or Config()
    return boto3.client("bedrock-runtime", region_name=cfg.bedrock_region)
```

- [ ] **Step 5: Write the test**

`tests/test_config.py`:

```python
from csagent.config import Config, aws_client


def test_config_defaults():
    cfg = Config()
    assert cfg.aws_endpoint_url == "http://localhost:4566"
    assert cfg.inbound_bucket == "cs-inbound-emails"
    assert cfg.event_bus == "cs-events"


def test_config_env_override(monkeypatch):
    monkeypatch.setenv("BEDROCK_MODEL_ID", "override-model")
    assert Config().bedrock_model_id == "override-model"


def test_aws_client_points_at_localstack():
    client = aws_client("s3")
    assert client.meta.endpoint_url == "http://localhost:4566"
```

- [ ] **Step 6: Install and run**

```bash
mise install
source .venv/bin/activate
uv pip install -e ".[dev]"
```

If the `gamelan` wheel build fails, confirm `cargo --version` works (from mise's rust), then retry `uv pip install -e ".[dev]"`. Then:

Run: `pytest tests/test_config.py -v`
Expected: 3 PASS

- [ ] **Step 7: Start LocalStack and verify**

```bash
docker compose up -d localstack
aws --endpoint-url=http://localhost:4566 s3 ls  # exits 0 (empty listing)
```

- [ ] **Step 8: Commit**

```bash
git add pyproject.toml docker-compose.yml src/csagent tests/test_config.py .gitignore mise.toml
git commit -m "chore: project scaffold, config, LocalStack compose"
```

---

### Task 2: Models and email parser

**Files:**
- Create: `src/csagent/models.py`
- Create: `src/csagent/ingress/__init__.py` (empty)
- Create: `src/csagent/ingress/parser.py`
- Create: `fixtures/emails/wismo_shipped.eml`
- Test: `tests/test_parser.py`

**Interfaces:**
- Consumes: nothing.
- Produces: `ParsedEmail(message_id, from_addr, subject, body)`, `Case(case_id, customer_email, subject, raw_email_ref, status, turn_count, trace_context, created_at, updated_at)`, `CaseStatus` literal, `now_iso() -> str`, `parse_email(raw: bytes) -> ParsedEmail`. Later plans add more models to `models.py`; this task creates the module.

- [ ] **Step 1: Write the failing test**

`tests/test_parser.py`:

```python
from pathlib import Path

from csagent.ingress.parser import parse_email

FIXTURE = Path("fixtures/emails/wismo_shipped.eml")


def test_parse_email_extracts_fields():
    parsed = parse_email(FIXTURE.read_bytes())
    assert parsed.from_addr == "dana@example.com"
    assert parsed.subject == "Where is my order O-1001?"
    assert "hasn't arrived" in parsed.body
    assert parsed.message_id == "<msg-wismo-1@example.com>"


def test_parse_email_prefers_plain_text_part():
    raw = (
        b"From: a@example.com\r\nTo: support@aureliahome.example\r\n"
        b"Subject: hi\r\nMessage-ID: <m1@example.com>\r\n"
        b"MIME-Version: 1.0\r\n"
        b'Content-Type: multipart/alternative; boundary="B"\r\n\r\n'
        b"--B\r\nContent-Type: text/plain\r\n\r\nplain body\r\n"
        b"--B\r\nContent-Type: text/html\r\n\r\n<p>html body</p>\r\n--B--\r\n"
    )
    assert parse_email(raw).body.strip() == "plain body"
```

- [ ] **Step 2: Write the fixture**

`fixtures/emails/wismo_shipped.eml`:

```
From: dana@example.com
To: support@aureliahome.example
Subject: Where is my order O-1001?
Message-ID: <msg-wismo-1@example.com>
Content-Type: text/plain

Hi, I ordered a walnut side table two weeks ago (order O-1001) and it
hasn't arrived yet. Can you tell me where it is?

Thanks,
Dana
```

(Use CRLF or LF line endings; Python's email parser accepts both.)

- [ ] **Step 3: Run test to verify it fails**

Run: `pytest tests/test_parser.py -v`
Expected: FAIL — `ModuleNotFoundError: csagent.ingress.parser`

- [ ] **Step 4: Write models.py**

```python
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field

CaseStatus = Literal["processing", "pending_review", "redrafting", "closed", "manual"]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class ParsedEmail(BaseModel):
    message_id: str
    from_addr: str
    subject: str
    body: str


class Case(BaseModel):
    case_id: str
    customer_email: str
    subject: str
    raw_email_ref: str  # S3 key in cs-inbound-emails
    status: CaseStatus = "processing"
    turn_count: int = 0
    trace_context: dict[str, str] = Field(default_factory=dict)
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)
```

- [ ] **Step 5: Write parser.py**

```python
import email
import email.policy

from csagent.models import ParsedEmail


def parse_email(raw: bytes) -> ParsedEmail:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    body_part = msg.get_body(preferencelist=("plain",))
    body = body_part.get_content() if body_part is not None else ""
    from_addr = email.utils.parseaddr(msg.get("From", ""))[1]
    return ParsedEmail(
        message_id=msg.get("Message-ID", "").strip(),
        from_addr=from_addr,
        subject=msg.get("Subject", "").strip(),
        body=body,
    )
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `pytest tests/test_parser.py -v`
Expected: 2 PASS

- [ ] **Step 7: Commit**

```bash
git add src/csagent/models.py src/csagent/ingress fixtures/emails/wismo_shipped.eml tests/test_parser.py
git commit -m "feat: Case/ParsedEmail models and RFC822 email parser"
```

---

### Task 3: Infra bootstrap and CaseStore

**Files:**
- Create: `src/csagent/stores/__init__.py` (empty)
- Create: `src/csagent/stores/dynamo.py`
- Create: `src/csagent/bootstrap.py`
- Test: `tests/test_case_store.py`
- Create: `tests/conftest.py`

**Interfaces:**
- Consumes: `Config`, `aws_client` (Task 1); `Case`, `now_iso` (Task 2).
- Produces: `bootstrap_local(cfg: Config | None = None) -> None` (idempotent: creates all 4 tables, both buckets, the event bus); `CaseStore(cfg: Config | None = None)` with `.put(case: Case) -> None`, `.get(case_id: str) -> Case | None`, `.set_status(case_id: str, status: CaseStatus) -> None`, `.increment_turn(case_id: str) -> int` (returns new count). All tables use the JSON-`data`-attribute pattern from Global Constraints.

- [ ] **Step 1: Write conftest with the localstack fixture**

`tests/conftest.py`:

```python
import pytest

from csagent.bootstrap import bootstrap_local
from csagent.config import Config, aws_client


@pytest.fixture(scope="session")
def localstack():
    """Bootstrap LocalStack resources once; skip suite if LocalStack is down."""
    cfg = Config()
    try:
        aws_client("s3", cfg).list_buckets()
    except Exception:
        pytest.skip("LocalStack not running on :4566 (docker compose up -d localstack)")
    bootstrap_local(cfg)
    return cfg
```

- [ ] **Step 2: Write the failing test**

`tests/test_case_store.py`:

```python
import uuid

import pytest

from csagent.models import Case
from csagent.stores.dynamo import CaseStore

pytestmark = pytest.mark.localstack


def make_case() -> Case:
    return Case(
        case_id=f"C-{uuid.uuid4().hex[:8]}",
        customer_email="dana@example.com",
        subject="Where is my order O-1001?",
        raw_email_ref="inbound/test.eml",
    )


def test_put_get_roundtrip(localstack):
    store = CaseStore()
    case = make_case()
    store.put(case)
    got = store.get(case.case_id)
    assert got == case


def test_get_missing_returns_none(localstack):
    assert CaseStore().get("C-nope") is None


def test_set_status_and_increment_turn(localstack):
    store = CaseStore()
    case = make_case()
    store.put(case)
    store.set_status(case.case_id, "manual")
    assert store.get(case.case_id).status == "manual"
    assert store.increment_turn(case.case_id) == 1
    assert store.increment_turn(case.case_id) == 2
    assert store.get(case.case_id).turn_count == 2
```

- [ ] **Step 3: Run test to verify it fails**

Run: `docker compose up -d localstack && pytest tests/test_case_store.py -v`
Expected: FAIL — `ModuleNotFoundError: csagent.stores.dynamo`

- [ ] **Step 4: Write bootstrap.py**

```python
from csagent.config import Config, aws_client

TABLES = ["cs-cases", "cs-review-items", "cs-customers", "cs-orders"]
KEY_ATTR = {"cs-cases": "case_id", "cs-review-items": "case_id", "cs-customers": "email", "cs-orders": "order_id"}


def bootstrap_local(cfg: Config | None = None) -> None:
    cfg = cfg or Config()
    ddb = aws_client("dynamodb", cfg)
    existing = ddb.list_tables()["TableNames"]
    for table in TABLES:
        if table not in existing:
            ddb.create_table(
                TableName=table,
                KeySchema=[{"AttributeName": KEY_ATTR[table], "KeyType": "HASH"}],
                AttributeDefinitions=[{"AttributeName": KEY_ATTR[table], "AttributeType": "S"}],
                BillingMode="PAY_PER_REQUEST",
            )
    s3 = aws_client("s3", cfg)
    have = {b["Name"] for b in s3.list_buckets()["Buckets"]}
    for bucket in [cfg.inbound_bucket, cfg.outbound_bucket]:
        if bucket not in have:
            s3.create_bucket(Bucket=bucket)
    events = aws_client("events", cfg)
    buses = {b["Name"] for b in events.list_event_buses()["EventBuses"]}
    if cfg.event_bus not in buses:
        events.create_event_bus(Name=cfg.event_bus)


if __name__ == "__main__":
    bootstrap_local()
    print("LocalStack resources ready")
```

- [ ] **Step 5: Write stores/dynamo.py**

```python
from csagent.config import Config, aws_client
from csagent.models import Case, CaseStatus, now_iso


class CaseStore:
    def __init__(self, cfg: Config | None = None):
        self._cfg = cfg or Config()
        self._ddb = aws_client("dynamodb", self._cfg)
        self._table = "cs-cases"

    def put(self, case: Case) -> None:
        self._ddb.put_item(
            TableName=self._table,
            Item={
                "case_id": {"S": case.case_id},
                "status": {"S": case.status},
                "data": {"S": case.model_dump_json()},
            },
        )

    def get(self, case_id: str) -> Case | None:
        resp = self._ddb.get_item(TableName=self._table, Key={"case_id": {"S": case_id}})
        if "Item" not in resp:
            return None
        return Case.model_validate_json(resp["Item"]["data"]["S"])

    def set_status(self, case_id: str, status: CaseStatus) -> None:
        case = self.get(case_id)
        if case is None:
            raise KeyError(case_id)
        case.status = status
        case.updated_at = now_iso()
        self.put(case)

    def increment_turn(self, case_id: str) -> int:
        case = self.get(case_id)
        if case is None:
            raise KeyError(case_id)
        case.turn_count += 1
        case.updated_at = now_iso()
        self.put(case)
        return case.turn_count
```

(Read-modify-write is fine here: the POC processes one workflow per case sequentially.)

- [ ] **Step 6: Run tests to verify they pass**

Run: `pytest tests/test_case_store.py -v`
Expected: 3 PASS

- [ ] **Step 7: Commit**

```bash
git add src/csagent/bootstrap.py src/csagent/stores tests/conftest.py tests/test_case_store.py
git commit -m "feat: LocalStack bootstrap and CaseStore"
```

---

### Task 4: Ingress simulator

**Files:**
- Create: `src/csagent/ingress/simulator.py`
- Test: `tests/test_ingress_simulator.py`

**Interfaces:**
- Consumes: `Config`, `aws_client` (Task 1).
- Produces: `send_email_fixture(path: str | Path, cfg: Config | None = None) -> str` — uploads the raw email to `s3://cs-inbound-emails/inbound/{uuid}.eml`, emits an EventBridge event on bus `cs-events` with `DetailType="EmailReceived"` and detail `{"bucket": ..., "key": ...}`, returns the S3 key. Also runnable as `python -m csagent.ingress.simulator <path-to-eml>`.

- [ ] **Step 1: Write the failing test**

`tests/test_ingress_simulator.py`:

```python
import pytest

from csagent.config import aws_client
from csagent.ingress.simulator import send_email_fixture

pytestmark = pytest.mark.localstack


def test_send_email_fixture_uploads_to_s3(localstack):
    key = send_email_fixture("fixtures/emails/wismo_shipped.eml")
    assert key.startswith("inbound/") and key.endswith(".eml")
    body = aws_client("s3").get_object(Bucket="cs-inbound-emails", Key=key)["Body"].read()
    assert b"O-1001" in body
```

(EventBridge delivery isn't asserted — LocalStack accepts `put_events` but there is no subscriber yet; the event exists so production wiring is shaped correctly.)

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_ingress_simulator.py -v`
Expected: FAIL — `ModuleNotFoundError: csagent.ingress.simulator`

- [ ] **Step 3: Write simulator.py**

```python
import json
import sys
import uuid
from pathlib import Path

from csagent.config import Config, aws_client


def send_email_fixture(path: str | Path, cfg: Config | None = None) -> str:
    cfg = cfg or Config()
    raw = Path(path).read_bytes()
    key = f"inbound/{uuid.uuid4().hex}.eml"
    aws_client("s3", cfg).put_object(Bucket=cfg.inbound_bucket, Key=key, Body=raw)
    aws_client("events", cfg).put_events(
        Entries=[
            {
                "EventBusName": cfg.event_bus,
                "Source": "csagent.ingress",
                "DetailType": "EmailReceived",
                "Detail": json.dumps({"bucket": cfg.inbound_bucket, "key": key}),
            }
        ]
    )
    return key


if __name__ == "__main__":
    print(send_email_fixture(sys.argv[1]))
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_ingress_simulator.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/csagent/ingress/simulator.py tests/test_ingress_simulator.py
git commit -m "feat: ingress simulator (S3 + EventBridge, SES-receipt shaped)"
```

---

### Task 5: Orchestrator ingest step

**Files:**
- Create: `src/csagent/deps.py`
- Create: `src/csagent/workflow/__init__.py` (empty)
- Create: `src/csagent/workflow/orchestrator.py`
- Test: `tests/test_orchestrator_ingest.py`

**Interfaces:**
- Consumes: everything above.
- Produces: `Deps` dataclass (`cfg: Config`, `cases: CaseStore`, classmethod `default() -> Deps`); `step_ingest(raw_email_key: str, deps: Deps) -> Case`; `async process_inbound(raw_email_key: str, deps: Deps) -> Case`. F2 extends `Deps` and `process_inbound` (agent step); F5 adds escalate routing; F7 adds the queue step. `step_ingest` is never renamed — F10 wraps these exact functions.

- [ ] **Step 1: Write the failing test**

`tests/test_orchestrator_ingest.py`:

```python
import pytest

from csagent.deps import Deps
from csagent.ingress.simulator import send_email_fixture
from csagent.workflow.orchestrator import process_inbound

pytestmark = pytest.mark.localstack


async def test_process_inbound_creates_case(localstack):
    key = send_email_fixture("fixtures/emails/wismo_shipped.eml")
    deps = Deps.default()
    case = await process_inbound(key, deps)
    assert case.customer_email == "dana@example.com"
    assert case.subject == "Where is my order O-1001?"
    assert case.raw_email_ref == key
    assert case.status == "processing"
    assert deps.cases.get(case.case_id) == case
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_orchestrator_ingest.py -v`
Expected: FAIL — `ModuleNotFoundError: csagent.deps`

- [ ] **Step 3: Write deps.py**

```python
from dataclasses import dataclass

from csagent.config import Config
from csagent.stores.dynamo import CaseStore


@dataclass
class Deps:
    cfg: Config
    cases: CaseStore

    @classmethod
    def default(cls) -> "Deps":
        cfg = Config()
        return cls(cfg=cfg, cases=CaseStore(cfg))
```

- [ ] **Step 4: Write workflow/orchestrator.py**

```python
import uuid

from csagent.config import aws_client
from csagent.deps import Deps
from csagent.ingress.parser import parse_email
from csagent.models import Case


def step_ingest(raw_email_key: str, deps: Deps) -> Case:
    """Workflow step 1 (PRD §4): read raw email from S3, parse, create Case."""
    obj = aws_client("s3", deps.cfg).get_object(Bucket=deps.cfg.inbound_bucket, Key=raw_email_key)
    parsed = parse_email(obj["Body"].read())
    case = Case(
        case_id=f"C-{uuid.uuid4().hex[:8]}",
        customer_email=parsed.from_addr,
        subject=parsed.subject,
        raw_email_ref=raw_email_key,
    )
    deps.cases.put(case)
    return case


async def process_inbound(raw_email_key: str, deps: Deps) -> Case:
    """Inbound pipeline. F1: ingest only. F2 adds the agent turn, F5 escalate
    routing, F7 the review queue step. F10 wraps this in durable execution."""
    case = step_ingest(raw_email_key, deps)
    return case
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `pytest tests/test_orchestrator_ingest.py -v`
Expected: PASS. Also run the full suite: `pytest -v` — all green.

- [ ] **Step 6: End-to-end smoke by hand**

```bash
python -m csagent.bootstrap
KEY=$(python -m csagent.ingress.simulator fixtures/emails/wismo_shipped.eml)
python -c "
import asyncio
from csagent.deps import Deps
from csagent.workflow.orchestrator import process_inbound
case = asyncio.run(process_inbound('$KEY', Deps.default()))
print(case.case_id, case.status)
"
```

Expected: prints a `C-…` id and `processing`.

- [ ] **Step 7: Commit**

```bash
git add src/csagent/deps.py src/csagent/workflow tests/test_orchestrator_ingest.py
git commit -m "feat: process_inbound ingest step creates Case from raw email"
```
