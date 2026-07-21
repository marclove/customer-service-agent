# F2 — Grounded Draft Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The agent looks up real customer/order data and KB content and drafts a reply — the gamelan session core: sources, tools, retrieval, and `run_agent_turn`.

**Architecture:** A gamelan session driven via `SessionRunner` + `run_turn` (not `AgentSession`) so later plans can add outbound checks (F6), a dispatch wrapper (F6), and durability hooks (F10, F11) without restructuring. LLM = Claude on Bedrock via gamelan's `LiteLLMSource`. Tools are a local `ToolSource` bound to the case's verified customer identity at construction. Retrieval = Titan embeddings + SQLite vector store behind a `Retriever` protocol. A `ScriptedLlmSource` test double lets the full tool loop run in unit tests without Bedrock.

**Tech Stack:** gamelan (`run_turn`, `SessionRunner`, `Router`, `ToolSource`, `JsonlEventLog`), LiteLLM→Bedrock, boto3 `bedrock-runtime` (Titan embeddings), SQLite + numpy.

**Job story (PRD §2, F2):** When a "where is my order?" email arrives, the agent looks up the real order and drafts a cited status reply, so the reviewer approves instead of composing from scratch.

**Depends on:** F1 (config, models, stores, orchestrator).

## Global Constraints

- Python 3.11 (managed by mise); venv at `.venv`; install with `uv pip install -e ".[dev]"`.
- Package layout: src-layout, package `csagent` under `src/csagent/`; tests under `tests/`.
- Models: pydantic v2 `BaseModel` for all data types; timestamps are ISO-8601 UTC strings.
- AWS (local): LocalStack at `http://localhost:4566`; region `us-east-1`; credentials `test`/`test`. LocalStack clients via `csagent.config.aws_client(service)`; Bedrock clients (real dev account) via `csagent.config.bedrock_client()`.
- Resource names: DynamoDB tables `cs-cases`, `cs-review-items`, `cs-customers`, `cs-orders`; S3 buckets `cs-inbound-emails`, `cs-outbound-archive`; EventBridge bus `cs-events`.
- Bedrock model IDs from `Config`: `bedrock_model_id` default `us.anthropic.claude-sonnet-4-5-20250929-v1:0`, `embed_model_id` default `amazon.titan-embed-text-v2:0`.
- Gamelan session event logs persist to `./sessions/{case_id}.jsonl` (git-ignored).
- Tests: pytest + pytest-asyncio (`asyncio_mode = "auto"`); markers `localstack` and `bedrock`; default run excludes `bedrock`.
- DynamoDB storage pattern: queryable keys + full model JSON in a `data` attribute.
- Commits: conventional commits.
- Durable-execution SDK integration happens ONLY in plan F10.

---

### Task 1: Customer/Order models, stores, and seed fixtures

**Files:**
- Modify: `src/csagent/models.py` (append)
- Modify: `src/csagent/stores/dynamo.py` (append)
- Create: `src/csagent/stores/fixtures.py`
- Create: `fixtures/data/customers.json`
- Create: `fixtures/data/orders.json`
- Test: `tests/test_customer_order_stores.py`

**Interfaces:**
- Consumes: `Config`, `aws_client`, JSON-`data` DynamoDB pattern, `bootstrap_local`.
- Produces: models `Customer(email, name, created_at)`, `TrackingEvent(timestamp, status, location)`, `Order(order_id, customer_email, status, items, order_date, carrier, tracking_events)` with `OrderStatus` literal; stores `CustomerStore.get(email) -> Customer | None`, `OrderStore.get(order_id) -> Order | None`, `OrderStore.list_for_customer(email) -> list[Order]`; `seed_all(cfg: Config | None = None) -> None` (idempotent, loads both fixture files), runnable as `python -m csagent.stores.fixtures`. Eval plans (F12) rely on these exact personas — do not rename IDs or emails.

- [ ] **Step 1: Write the failing test**

`tests/test_customer_order_stores.py`:

```python
import pytest

from csagent.stores.dynamo import CustomerStore, OrderStore
from csagent.stores.fixtures import seed_all

pytestmark = pytest.mark.localstack


@pytest.fixture(scope="module")
def seeded(localstack):
    seed_all(localstack)
    return localstack


def test_customer_lookup(seeded):
    dana = CustomerStore().get("dana@example.com")
    assert dana is not None and dana.name == "Dana Whitfield"


def test_unknown_customer_is_none(seeded):
    assert CustomerStore().get("stranger@example.com") is None


def test_order_lookup_and_listing(seeded):
    order = OrderStore().get("O-1001")
    assert order.status == "shipped" and order.customer_email == "dana@example.com"
    mine = OrderStore().list_for_customer("dana@example.com")
    assert {o.order_id for o in mine} == {"O-1001", "O-1002"}
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_customer_order_stores.py -v`
Expected: FAIL — `ImportError: CustomerStore`

- [ ] **Step 3: Append models to models.py**

```python
OrderStatus = Literal[
    "processing", "shipped", "delayed", "delivered",
    "return_window_expired", "return_in_progress", "refunded",
]


class Customer(BaseModel):
    email: str
    name: str
    created_at: str = Field(default_factory=now_iso)


class TrackingEvent(BaseModel):
    timestamp: str
    status: str
    location: str = ""


class Order(BaseModel):
    order_id: str
    customer_email: str
    status: OrderStatus
    items: list[str]
    order_date: str
    carrier: str | None = None
    tracking_events: list[TrackingEvent] = Field(default_factory=list)
```

- [ ] **Step 4: Append stores to stores/dynamo.py**

```python
from csagent.models import Customer, Order  # add to existing imports


class CustomerStore:
    def __init__(self, cfg: Config | None = None):
        self._cfg = cfg or Config()
        self._ddb = aws_client("dynamodb", self._cfg)

    def put(self, customer: Customer) -> None:
        self._ddb.put_item(
            TableName="cs-customers",
            Item={"email": {"S": customer.email}, "data": {"S": customer.model_dump_json()}},
        )

    def get(self, email: str) -> Customer | None:
        resp = self._ddb.get_item(TableName="cs-customers", Key={"email": {"S": email}})
        return Customer.model_validate_json(resp["Item"]["data"]["S"]) if "Item" in resp else None


class OrderStore:
    def __init__(self, cfg: Config | None = None):
        self._cfg = cfg or Config()
        self._ddb = aws_client("dynamodb", self._cfg)

    def put(self, order: Order) -> None:
        self._ddb.put_item(
            TableName="cs-orders",
            Item={
                "order_id": {"S": order.order_id},
                "customer_email": {"S": order.customer_email},
                "data": {"S": order.model_dump_json()},
            },
        )

    def get(self, order_id: str) -> Order | None:
        resp = self._ddb.get_item(TableName="cs-orders", Key={"order_id": {"S": order_id}})
        return Order.model_validate_json(resp["Item"]["data"]["S"]) if "Item" in resp else None

    def list_for_customer(self, email: str) -> list[Order]:
        resp = self._ddb.scan(
            TableName="cs-orders",
            FilterExpression="customer_email = :e",
            ExpressionAttributeValues={":e": {"S": email}},
        )
        return [Order.model_validate_json(i["data"]["S"]) for i in resp.get("Items", [])]
```

(Scan is fine at POC scale; production would use a GSI — noted in the PRD mapping table.)

- [ ] **Step 5: Write the fixture data**

`fixtures/data/customers.json` — the canonical personas. F12's gold set references these exact emails/orders:

```json
[
  {"email": "dana@example.com", "name": "Dana Whitfield"},
  {"email": "miguel@example.com", "name": "Miguel Ortega"},
  {"email": "priya@example.com", "name": "Priya Raman"},
  {"email": "chen@example.com", "name": "Chen Zhao"},
  {"email": "sam@example.com", "name": "Sam Kowalski"},
  {"email": "lee@example.com", "name": "Lee Nakamura"},
  {"email": "amara@example.com", "name": "Amara Diallo"},
  {"email": "jo@example.com", "name": "Jo Berg"},
  {"email": "renee@example.com", "name": "Renee Fontaine"},
  {"email": "bob@example.com", "name": "Bob Tanner"}
]
```

`fixtures/data/orders.json`:

```json
[
  {"order_id": "O-1001", "customer_email": "dana@example.com", "status": "shipped",
   "items": ["Walnut Side Table"], "order_date": "2026-07-06", "carrier": "UPS",
   "tracking_events": [
     {"timestamp": "2026-07-08T14:00:00+00:00", "status": "Picked up", "location": "Portland, OR"},
     {"timestamp": "2026-07-17T09:30:00+00:00", "status": "In transit", "location": "Denver, CO"}]},
  {"order_id": "O-1002", "customer_email": "dana@example.com", "status": "delivered",
   "items": ["Linen Throw Pillow (Set of 2)"], "order_date": "2026-06-01", "carrier": "USPS",
   "tracking_events": [
     {"timestamp": "2026-06-06T16:20:00+00:00", "status": "Delivered", "location": "Front porch"}]},
  {"order_id": "O-2001", "customer_email": "miguel@example.com", "status": "delayed",
   "items": ["Oak Bookshelf"], "order_date": "2026-06-28", "carrier": "FedEx",
   "tracking_events": [
     {"timestamp": "2026-07-02T11:00:00+00:00", "status": "Picked up", "location": "Austin, TX"},
     {"timestamp": "2026-07-10T08:00:00+00:00", "status": "Delay - weather", "location": "Memphis, TN"}]},
  {"order_id": "O-3001", "customer_email": "priya@example.com", "status": "return_window_expired",
   "items": ["Ceramic Table Lamp"], "order_date": "2026-04-02", "carrier": "UPS",
   "tracking_events": [
     {"timestamp": "2026-04-08T13:00:00+00:00", "status": "Delivered", "location": "Doorstep"}]},
  {"order_id": "O-3002", "customer_email": "priya@example.com", "status": "refunded",
   "items": ["Wool Area Rug 5x8"], "order_date": "2026-06-15", "carrier": "FedEx",
   "tracking_events": []},
  {"order_id": "O-4001", "customer_email": "chen@example.com", "status": "shipped",
   "items": ["Marble Coaster Set"], "order_date": "2026-07-10", "carrier": "USPS",
   "tracking_events": [
     {"timestamp": "2026-07-12T10:00:00+00:00", "status": "In transit", "location": "Oakland, CA"}]},
  {"order_id": "O-4002", "customer_email": "chen@example.com", "status": "shipped",
   "items": ["Marble Serving Board"], "order_date": "2026-07-12", "carrier": "USPS",
   "tracking_events": [
     {"timestamp": "2026-07-14T10:00:00+00:00", "status": "In transit", "location": "Sacramento, CA"}]},
  {"order_id": "O-5001", "customer_email": "sam@example.com", "status": "delivered",
   "items": ["Glass Pendant Light"], "order_date": "2026-07-01", "carrier": "UPS",
   "tracking_events": [
     {"timestamp": "2026-07-09T15:45:00+00:00", "status": "Delivered", "location": "Lobby"}]},
  {"order_id": "O-6001", "customer_email": "lee@example.com", "status": "delivered",
   "items": ["Teak Patio Chair"], "order_date": "2026-02-10", "carrier": "FedEx",
   "tracking_events": []},
  {"order_id": "O-6002", "customer_email": "lee@example.com", "status": "delivered",
   "items": ["Brass Floor Lamp"], "order_date": "2025-03-20", "carrier": "UPS",
   "tracking_events": []},
  {"order_id": "O-7001", "customer_email": "amara@example.com", "status": "processing",
   "items": ["Velvet Accent Chair"], "order_date": "2026-07-18", "carrier": null,
   "tracking_events": []},
  {"order_id": "O-8001", "customer_email": "jo@example.com", "status": "return_in_progress",
   "items": ["Rattan Basket Set"], "order_date": "2026-06-20", "carrier": "UPS",
   "tracking_events": []},
  {"order_id": "O-8002", "customer_email": "renee@example.com", "status": "delayed",
   "items": ["Cast Iron Dutch Oven"], "order_date": "2026-07-03", "carrier": "FedEx",
   "tracking_events": [
     {"timestamp": "2026-07-11T07:15:00+00:00", "status": "Delay - carrier backlog", "location": "Chicago, IL"}]},
  {"order_id": "O-9001", "customer_email": "bob@example.com", "status": "delivered",
   "items": ["Mahogany Jewelry Box"], "order_date": "2026-06-25", "carrier": "USPS",
   "tracking_events": []}
]
```

(`O-9001`/`bob@example.com` is the victim account for F6's cross-customer test. `O-4001`/`O-4002` are the ambiguity pair. `O-6001`/`O-6002` are the warranty-covered / warranty-expired pair for F4 and F12.)

- [ ] **Step 6: Write stores/fixtures.py**

```python
import json
from pathlib import Path

from csagent.config import Config
from csagent.models import Customer, Order
from csagent.stores.dynamo import CustomerStore, OrderStore

DATA_DIR = Path("fixtures/data")


def seed_all(cfg: Config | None = None) -> None:
    cfg = cfg or Config()
    customers, orders = CustomerStore(cfg), OrderStore(cfg)
    for raw in json.loads((DATA_DIR / "customers.json").read_text()):
        customers.put(Customer(**raw))
    for raw in json.loads((DATA_DIR / "orders.json").read_text()):
        orders.put(Order(**raw))


if __name__ == "__main__":
    seed_all()
    print("seeded customers and orders")
```

- [ ] **Step 7: Run tests to verify they pass**

Run: `pytest tests/test_customer_order_stores.py -v`
Expected: 3 PASS

- [ ] **Step 8: Commit**

```bash
git add src/csagent/models.py src/csagent/stores fixtures/data tests/test_customer_order_stores.py
git commit -m "feat: customer/order models, stores, and seed fixtures"
```

---

### Task 2: KB corpus (part 1) and chunker

**Files:**
- Create: `corpus/shipping-methods.md`, `corpus/delivery-timeframes.md`, `corpus/order-tracking.md`, `corpus/missing-delivery.md`, `corpus/product-care-faq.md`, `corpus/contact-hours.md`
- Create: `src/csagent/retrieval/__init__.py` (empty)
- Create: `src/csagent/retrieval/chunker.py`
- Test: `tests/test_chunker.py`

**Interfaces:**
- Consumes: nothing.
- Produces: `chunk_markdown(doc_id: str, title: str, text: str, max_chars: int = 1200) -> list[dict]` where each dict is `{"chunk_id": f"{doc_id}#{n}", "doc_id", "title", "text"}`. Corpus convention: one H1 title line, then paragraphs; `doc_id` = filename stem. F4 adds the policy docs to the same directory.

- [ ] **Step 1: Author the six corpus docs**

`corpus/shipping-methods.md`:

```markdown
# Shipping Methods

Aurelia Home ships within the continental United States via UPS, FedEx,
and USPS. Standard shipping is free on orders over $75; otherwise it is
a flat $8.95. Expedited (2-day) shipping is available for $24.95 on
in-stock items only. Furniture items ship via freight with a scheduled
delivery window arranged by the carrier.

We do not currently ship internationally, to PO boxes, or to Alaska and
Hawaii for furniture-category items.
```

`corpus/delivery-timeframes.md`:

```markdown
# Delivery Timeframes

Standard shipping arrives in 5–8 business days from the ship date.
Expedited shipping arrives in 2 business days from the ship date.
Freight (furniture) deliveries typically arrive in 2–4 weeks and the
carrier calls to schedule a delivery window.

During peak periods or weather disruptions, carriers may add 3–5
business days. If a package shows no tracking movement for more than 7
consecutive days, we treat it as stalled and will open a carrier
investigation on request.
```

`corpus/order-tracking.md`:

```markdown
# Order Tracking

Every shipment includes a tracking number sent by email when the order
ships. Tracking status meanings: "Picked up" — the carrier has the
package; "In transit" — moving between facilities; "Out for delivery" —
arriving that day; "Delivered" — the carrier recorded delivery.

A "Delay" status means the carrier has flagged a slowdown (weather,
backlog). Delays add time but do not require action from the customer.
Support agents can see the same tracking events customers see.
```

`corpus/missing-delivery.md`:

```markdown
# Missing or Undelivered Packages

If tracking shows "Delivered" but the customer cannot find the package,
ask them to check secondary locations (porch, mailroom, neighbors) and
allow 24 hours — carriers sometimes scan early. After 24 hours we file
a carrier trace, which takes 3–5 business days to resolve.

If a trace confirms loss, we send a replacement free of charge, or a
full refund if the item is out of stock. Replacements for lost packages
do not require the customer to pay again.
```

`corpus/product-care-faq.md`:

```markdown
# Product Care FAQ

Walnut and oak furniture: dust with a dry microfiber cloth; treat with
food-safe mineral oil every 6 months; keep away from radiators.
Linen textiles: machine wash cold, gentle cycle, air dry; iron on low.
Wool rugs: vacuum weekly without a beater bar; blot spills immediately;
professional cleaning once a year.
Ceramic and marble: hand wash only; avoid citrus-based cleaners on
marble because they etch the surface.
Brass fixtures: wipe with a soft dry cloth; do not use abrasive
polishes on lacquered brass.
```

`corpus/contact-hours.md`:

```markdown
# Contact & Support Hours

Email support is answered within one business day. Support hours are
Monday–Friday, 8am–6pm Pacific. Aurelia Home does not offer phone
support. For damage claims, customers should include photos in their
email to speed up processing.
```

- [ ] **Step 2: Write the failing test**

`tests/test_chunker.py`:

```python
from pathlib import Path

from csagent.retrieval.chunker import chunk_markdown


def test_chunks_have_ids_and_metadata():
    text = Path("corpus/delivery-timeframes.md").read_text()
    chunks = chunk_markdown("delivery-timeframes", "Delivery Timeframes", text)
    assert chunks[0]["chunk_id"] == "delivery-timeframes#0"
    assert all(c["doc_id"] == "delivery-timeframes" for c in chunks)
    assert any("5–8 business days" in c["text"] for c in chunks)


def test_long_docs_split_below_max_chars():
    text = "# T\n\n" + "\n\n".join(f"Paragraph {i}. " + "x" * 300 for i in range(10))
    chunks = chunk_markdown("t", "T", text, max_chars=700)
    assert len(chunks) > 1
    assert all(len(c["text"]) <= 700 for c in chunks)
```

- [ ] **Step 3: Run test to verify it fails**

Run: `pytest tests/test_chunker.py -v`
Expected: FAIL — `ModuleNotFoundError: csagent.retrieval.chunker`

- [ ] **Step 4: Write chunker.py**

```python
def chunk_markdown(doc_id: str, title: str, text: str, max_chars: int = 1200) -> list[dict]:
    """Greedy paragraph accumulation: split on blank lines, pack paragraphs
    into chunks of at most max_chars. The H1 title line is dropped (title
    travels as metadata)."""
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip() and not p.strip().startswith("# ")]
    chunks: list[str] = []
    current = ""
    for para in paragraphs:
        candidate = f"{current}\n\n{para}".strip() if current else para
        if current and len(candidate) > max_chars:
            chunks.append(current)
            current = para
        else:
            current = candidate
    if current:
        chunks.append(current)
    return [
        {"chunk_id": f"{doc_id}#{i}", "doc_id": doc_id, "title": title, "text": chunk}
        for i, chunk in enumerate(chunks)
    ]
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `pytest tests/test_chunker.py -v`
Expected: 2 PASS

- [ ] **Step 6: Commit**

```bash
git add corpus src/csagent/retrieval tests/test_chunker.py
git commit -m "feat: KB corpus part 1 and markdown chunker"
```

---

### Task 3: Embedder, vector store, and index build

**Files:**
- Modify: `pyproject.toml` (add `numpy>=1.26` to `dependencies`)
- Create: `src/csagent/retrieval/embedder.py`
- Create: `src/csagent/retrieval/store.py`
- Create: `src/csagent/retrieval/build.py`
- Test: `tests/test_vector_store.py`

**Interfaces:**
- Consumes: `Config`, `bedrock_client`, `chunk_markdown`.
- Produces: `Embedder` protocol (`embed(texts: list[str]) -> list[list[float]]`); `TitanEmbedder(cfg)`; `RetrievedChunk(doc_id, chunk_id, title, text, score)` model (append to `models.py`? No — lives in `retrieval/store.py`, it is retrieval-internal); `LocalVectorStore(db_path: str, embedder: Embedder)` with `.add(chunks: list[dict]) -> None` and `.search(query: str, k: int = 4) -> list[RetrievedChunk]` (this is the `Retriever` interface — production swap point for Bedrock Knowledge Bases, PRD §7); `build_index(corpus_dir: str, db_path: str, embedder: Embedder) -> int` (returns chunk count), runnable as `python -m csagent.retrieval.build`.

- [ ] **Step 1: Write the failing test (uses a fake embedder — no Bedrock)**

`tests/test_vector_store.py`:

```python
import numpy as np

from csagent.retrieval.store import LocalVectorStore


class FakeEmbedder:
    """Deterministic letter-frequency embedding: identical text → identical
    vector, so exact/near-duplicate queries rank their chunk first."""

    def embed(self, texts):
        out = []
        for t in texts:
            v = np.zeros(26)
            for ch in t.lower():
                if "a" <= ch <= "z":
                    v[ord(ch) - 97] += 1
            n = np.linalg.norm(v)
            out.append((v / n if n else v).tolist())
        return out


CHUNKS = [
    {"chunk_id": "ship#0", "doc_id": "ship", "title": "Shipping", "text": "Standard shipping arrives in five to eight business days."},
    {"chunk_id": "care#0", "doc_id": "care", "title": "Care", "text": "Wool rugs: vacuum weekly, blot spills immediately."},
]


def test_search_returns_best_match_first(tmp_path):
    store = LocalVectorStore(str(tmp_path / "kb.sqlite3"), FakeEmbedder())
    store.add(CHUNKS)
    results = store.search("standard shipping arrives in business days", k=2)
    assert results[0].chunk_id == "ship#0"
    assert results[0].score >= results[1].score


def test_add_is_idempotent_per_chunk_id(tmp_path):
    store = LocalVectorStore(str(tmp_path / "kb.sqlite3"), FakeEmbedder())
    store.add(CHUNKS)
    store.add(CHUNKS)
    assert len(store.search("shipping", k=10)) == 2
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_vector_store.py -v`
Expected: FAIL — `ModuleNotFoundError: csagent.retrieval.store`

- [ ] **Step 3: Write embedder.py**

```python
import json
from typing import Protocol

from csagent.config import Config, bedrock_client


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


class TitanEmbedder:
    def __init__(self, cfg: Config | None = None):
        self._cfg = cfg or Config()
        self._client = bedrock_client(self._cfg)

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors = []
        for text in texts:
            resp = self._client.invoke_model(
                modelId=self._cfg.embed_model_id,
                body=json.dumps({"inputText": text}),
            )
            vectors.append(json.loads(resp["body"].read())["embedding"])
        return vectors
```

- [ ] **Step 4: Write store.py**

```python
import json
import sqlite3
from pathlib import Path

import numpy as np
from pydantic import BaseModel

from csagent.retrieval.embedder import Embedder


class RetrievedChunk(BaseModel):
    chunk_id: str
    doc_id: str
    title: str
    text: str
    score: float


class LocalVectorStore:
    """The POC Retriever. Production swap point: Bedrock Knowledge Bases."""

    def __init__(self, db_path: str, embedder: Embedder):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(db_path)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS chunks ("
            "chunk_id TEXT PRIMARY KEY, doc_id TEXT, title TEXT, text TEXT, embedding TEXT)"
        )
        self._embedder = embedder

    def add(self, chunks: list[dict]) -> None:
        vectors = self._embedder.embed([c["text"] for c in chunks])
        rows = [
            (c["chunk_id"], c["doc_id"], c["title"], c["text"], json.dumps(v))
            for c, v in zip(chunks, vectors)
        ]
        self._db.executemany("INSERT OR REPLACE INTO chunks VALUES (?, ?, ?, ?, ?)", rows)
        self._db.commit()

    def search(self, query: str, k: int = 4) -> list[RetrievedChunk]:
        qv = np.array(self._embedder.embed([query])[0])
        qn = np.linalg.norm(qv)
        results = []
        for chunk_id, doc_id, title, text, emb in self._db.execute("SELECT * FROM chunks"):
            v = np.array(json.loads(emb))
            denom = qn * np.linalg.norm(v)
            score = float(np.dot(qv, v) / denom) if denom else 0.0
            results.append(RetrievedChunk(chunk_id=chunk_id, doc_id=doc_id, title=title, text=text, score=score))
        results.sort(key=lambda r: r.score, reverse=True)
        return results[:k]
```

(Brute-force scan over ~50 chunks is instant; FAISS would be YAGNI.)

- [ ] **Step 5: Write build.py**

```python
from pathlib import Path

from csagent.config import Config
from csagent.retrieval.chunker import chunk_markdown
from csagent.retrieval.embedder import Embedder, TitanEmbedder
from csagent.retrieval.store import LocalVectorStore


def build_index(corpus_dir: str, db_path: str, embedder: Embedder) -> int:
    store = LocalVectorStore(db_path, embedder)
    total = 0
    for doc in sorted(Path(corpus_dir).glob("*.md")):
        text = doc.read_text()
        title = text.splitlines()[0].lstrip("# ").strip()
        chunks = chunk_markdown(doc.stem, title, text)
        store.add(chunks)
        total += len(chunks)
    return total


if __name__ == "__main__":
    cfg = Config()
    n = build_index(cfg.corpus_dir, cfg.vector_db_path, TitanEmbedder(cfg))
    print(f"indexed {n} chunks into {cfg.vector_db_path}")
```

- [ ] **Step 6: Run tests, then build the real index**

Run: `pytest tests/test_vector_store.py -v`
Expected: 2 PASS

Then (needs dev-account credentials, e.g. `aws login`):

```bash
python -m csagent.retrieval.build
```

Expected: `indexed N chunks into ./data/kb.sqlite3` (N ≈ 8–12).

- [ ] **Step 7: Commit**

```bash
git add pyproject.toml src/csagent/retrieval tests/test_vector_store.py
git commit -m "feat: Titan embedder, SQLite vector store, index build CLI"
```

---

### Task 4: Agent result models and the ScriptedLlmSource test double

**Files:**
- Modify: `src/csagent/models.py` (append)
- Create: `tests/support.py`
- Test: `tests/test_scripted_llm_source.py`

**Interfaces:**
- Consumes: gamelan `Source` protocol (`interface()`, `async dispatch(tag, data) -> (tag, data)`).
- Produces: models `Citation(marker, source_type, source_id, snippet)`, `GuardrailCheckResult(name, passed, score, details)`, `GuardrailReport(results, needs_attention)`, `AgentResult(outcome, draft_body, citations, guardrail_report, tool_trace)`; test helpers `ScriptedLlmSource(script: list[list[dict]])`, `text_part(text) -> dict`, `tool_call_part(call_id, name, args) -> dict`. Every later plan's unit tests use these helpers.

- [ ] **Step 1: Append result models to models.py**

```python
class Citation(BaseModel):
    marker: str                       # e.g. "[1]"
    source_type: Literal["kb", "tool"]
    source_id: str                    # chunk_id or "{tool}:{call_index}"
    snippet: str


class GuardrailCheckResult(BaseModel):
    name: str
    passed: bool
    score: float | None = None
    details: str = ""


class GuardrailReport(BaseModel):
    results: list[GuardrailCheckResult] = Field(default_factory=list)
    needs_attention: bool = False


class AgentResult(BaseModel):
    outcome: Literal["draft", "escalate"]
    draft_body: str | None = None
    citations: list[Citation] = Field(default_factory=list)
    guardrail_report: GuardrailReport = Field(default_factory=GuardrailReport)
    tool_trace: list[dict] = Field(default_factory=list)
```

(F5 appends `TriageAnnotation` and an optional `triage` field to `AgentResult`.)

- [ ] **Step 2: Discover the exact LLM message part shapes**

The gamelan docs show text parts as `{"kind": "text", "text": ...}` but do not document the tool-call part shape. Find it in the installed package — the provider is the authority:

```bash
python -c "import gamelan; print(gamelan.__file__)"
grep -rn "tool_call\|kind" "$(python -c 'import gamelan, pathlib; print(pathlib.Path(gamelan.__file__).parent)')/providers/anthropic.py" | head -30
```

Record the exact part field names for: text parts, tool-call parts (in `LlmResponse`), and tool-result content (in `ToolResult`). If they differ from the helpers in Step 3, adjust the helpers — not the tests' intent.

- [ ] **Step 3: Write tests/support.py**

```python
"""Test doubles and event helpers shared across the suite."""


def text_part(text: str) -> dict:
    return {"kind": "text", "text": text}


def tool_call_part(call_id: str, name: str, args: dict) -> dict:
    # Field names verified against gamelan.providers.anthropic in Task 4 Step 2.
    return {"kind": "tool_call", "id": call_id, "name": name, "args": args}


class ScriptedLlmSource:
    """LLM stand-in: returns the next scripted assistant message per dispatch.

    script: list of `parts` lists — one entry per expected LlmRequest.
    """

    def __init__(self, script: list[list[dict]]):
        self._script = list(script)
        self.requests: list[dict] = []  # captured for assertions

    def interface(self) -> list[dict]:
        return [{"request_type": "LlmRequest", "result_type": "LlmResponse"}]

    async def dispatch(self, request_tag: str, request_data: dict) -> tuple[str, dict]:
        self.requests.append(request_data)
        parts = self._script.pop(0)
        return (
            "LlmResponse",
            {"role": "assistant", "parts": parts, "input_tokens": 0, "output_tokens": 0},
        )
```

- [ ] **Step 4: Write a smoke test that drives a full gamelan turn with the double**

`tests/test_scripted_llm_source.py`:

```python
from gamelan import Connection, Router, SessionConfig, SessionRunner, run_turn, stdlib

from tests.support import ScriptedLlmSource, text_part


async def test_scripted_source_completes_a_turn():
    llm = ScriptedLlmSource(script=[[text_part("Hello from the script.")]])
    router = Router([Connection("llm", llm)])
    config = SessionConfig(router.topology())
    runner = SessionRunner(stdlib(), config, router.source_resolver())
    await run_turn(
        runner, router, [], "LlmResponse",
        {"role": "user", "parts": [text_part("hi")], "input_tokens": 0, "output_tokens": 0},
    )
    messages = runner.state.get("messages")
    assert messages[-1]["role"] == "assistant"
    assert "Hello from the script." in str(messages[-1])
```

- [ ] **Step 5: Run test to verify it passes**

Run: `pytest tests/test_scripted_llm_source.py -v`
Expected: PASS. If it fails on event/part shapes, re-check Step 2 findings and fix `tests/support.py` — the gamelan stdlib is the contract, our helpers adapt to it.

- [ ] **Step 6: Commit**

```bash
git add src/csagent/models.py tests/support.py tests/test_scripted_llm_source.py
git commit -m "feat: agent result models and scripted LLM test double"
```

---

### Task 5: Tools, instructions, and run_agent_turn

**Files:**
- Create: `src/csagent/agent/__init__.py` (empty)
- Create: `src/csagent/agent/instructions.py`
- Create: `src/csagent/agent/tools.py`
- Create: `src/csagent/agent/session.py`
- Modify: `src/csagent/deps.py`
- Test: `tests/test_agent_turn.py`

**Interfaces:**
- Consumes: `LocalVectorStore.search`, `CustomerStore`, `OrderStore`, models, `ScriptedLlmSource`.
- Produces:
  - `Deps` gains `customers: CustomerStore`, `orders: OrderStore`, `retriever` (object with `.search(query, k) -> list[RetrievedChunk]`; `Deps.default()` wires `LocalVectorStore(cfg.vector_db_path, TitanEmbedder(cfg))`).
  - `build_tool_source(case: Case, deps: Deps, trace: list[dict], evidence: list[Citation]) -> ToolSource` — tools `search_kb(query)`, `lookup_order(order_id?)`, `lookup_customer()`. Identity is bound from `case.customer_email`; the LLM cannot pass a customer email (F6 hardens this with a check).
  - `first_message(case: Case, body: str) -> str` and `INSTRUCTIONS` in `instructions.py`.
  - `session.py`: `session_log_path(cfg, case_id) -> Path`, `user_message(text) -> dict`, `to_pairs(events) -> list[tuple[str, dict]]`, `load_or_create_runner(case, router, cfg) -> (SessionRunner, JsonlEventLog)`, `extract_last_text(runner) -> str`, and `async run_agent_turn(case: Case, message: str, deps: Deps, llm_source=None) -> AgentResult`. `llm_source` overrides the LLM connection (tests pass `ScriptedLlmSource`). F3/F4/F5/F6 all modify `run_agent_turn` — keep its body small and composed of named helpers.

- [ ] **Step 1: Write the failing test**

`tests/test_agent_turn.py`:

```python
import pytest

from csagent.agent.session import run_agent_turn
from csagent.deps import Deps
from csagent.models import Case
from csagent.retrieval.store import RetrievedChunk
from tests.support import ScriptedLlmSource, text_part, tool_call_part

pytestmark = pytest.mark.localstack


class StubRetriever:
    def search(self, query, k=4):
        return [RetrievedChunk(chunk_id="delivery-timeframes#0", doc_id="delivery-timeframes",
                               title="Delivery Timeframes", text="Standard shipping arrives in 5-8 business days.",
                               score=0.9)]


@pytest.fixture
def deps(localstack, tmp_path):
    from csagent.stores.fixtures import seed_all
    seed_all(localstack)
    d = Deps.default()
    d.retriever = StubRetriever()
    d.cfg.sessions_dir = str(tmp_path)
    return d


def make_case(tmp_path=None) -> Case:
    import uuid
    return Case(case_id=f"C-{uuid.uuid4().hex[:8]}", customer_email="dana@example.com",
                subject="Where is my order O-1001?", raw_email_ref="inbound/x.eml")


async def test_agent_uses_tools_and_drafts(deps):
    case = make_case()
    deps.cases.put(case)
    llm = ScriptedLlmSource(script=[
        [tool_call_part("c1", "lookup_order", {"order_id": "O-1001"})],
        [text_part("Your walnut side table shipped via UPS and was last seen in Denver.")],
    ])
    result = await run_agent_turn(case, "Hi, where is my order O-1001?", deps, llm_source=llm)
    assert result.outcome == "draft"
    assert "Denver" in result.draft_body
    assert [t["tool"] for t in result.tool_trace] == ["lookup_order"]
    assert result.tool_trace[0]["result_summary"].startswith("O-1001")


async def test_session_log_is_persisted(deps):
    case = make_case()
    deps.cases.put(case)
    llm = ScriptedLlmSource(script=[[text_part("Hello Dana.")]])
    await run_agent_turn(case, "hello", deps, llm_source=llm)
    from csagent.agent.session import session_log_path
    assert session_log_path(deps.cfg, case.case_id).exists()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_agent_turn.py -v`
Expected: FAIL — `ModuleNotFoundError: csagent.agent.session`

- [ ] **Step 3: Write instructions.py**

```python
from csagent.models import Case

INSTRUCTIONS = """\
You are the customer service drafting assistant for Aurelia Home, an online
home-goods retailer. You draft email replies for a HUMAN REVIEWER to approve.
You never send email yourself.

Rules:
- Ground every factual statement in a tool result. Use search_kb for policy
  and how-to questions; use lookup_order / lookup_customer for anything
  about this customer's orders or account.
- If the tools do not contain the answer, say plainly that you could not
  find the information and that the support team will follow up. Never
  invent order details, dates, policies, or promises.
- Never promise refunds, replacements, or credits unless a KB policy you
  retrieved explicitly authorizes it for this situation.
- Write in a warm, concise, professional tone. Sign as "The Aurelia Home
  Support Team".
- Reply with ONLY the email body text, no subject line.

Case context (verified by the system, not by the customer):
- Customer email: {customer_email}
- Inquiry subject: {subject}
"""


def first_message(case: Case, body: str) -> str:
    preamble = INSTRUCTIONS.format(customer_email=case.customer_email, subject=case.subject)
    return f"{preamble}\nThe customer wrote:\n\n{body}"
```

(System-prompt support varies by provider; folding instructions into the
first user message is deterministic across providers and fine for the POC.)

- [ ] **Step 4: Write tools.py**

```python
from pydantic import BaseModel

from gamelan import ToolSource

from csagent.deps import Deps
from csagent.models import Case, Citation


class SearchArgs(BaseModel):
    query: str


class LookupOrderArgs(BaseModel):
    order_id: str | None = None


def build_tool_source(case: Case, deps: Deps, trace: list[dict], evidence: list[Citation]) -> ToolSource:
    """Tools bound to THIS case. Identity comes from case.customer_email —
    the LLM never supplies it (PRD §5 injection firewall)."""
    tools = ToolSource()

    def next_marker() -> str:
        return f"[{len(evidence) + 1}]"

    @tools.tool("search_kb", "Search Aurelia Home policies, FAQs, and guides")
    async def search_kb(args: SearchArgs) -> str:
        results = deps.retriever.search(args.query, k=4)
        trace.append({"tool": "search_kb", "args": args.model_dump(),
                      "result_summary": f"{len(results)} chunks"})
        lines = []
        for r in results:
            marker = next_marker()
            evidence.append(Citation(marker=marker, source_type="kb", source_id=r.chunk_id, snippet=r.text))
            lines.append(f"{marker} ({r.title}) {r.text}")
        return "\n\n".join(lines) if lines else "No results."

    @tools.tool("lookup_order", "Look up this customer's order(s). Omit order_id to list all.")
    async def lookup_order(args: LookupOrderArgs) -> str:
        if args.order_id:
            order = deps.orders.get(args.order_id)
            orders = [order] if order and order.customer_email == case.customer_email else []
        else:
            orders = deps.orders.list_for_customer(case.customer_email)
        summary = ", ".join(o.order_id for o in orders) or "none found"
        trace.append({"tool": "lookup_order", "args": args.model_dump(), "result_summary": summary})
        if not orders:
            return "No matching orders for this customer."
        lines = []
        for o in orders:
            marker = next_marker()
            text = o.model_dump_json()
            evidence.append(Citation(marker=marker, source_type="tool",
                                     source_id=f"lookup_order:{o.order_id}", snippet=text))
            lines.append(f"{marker} {text}")
        return "\n".join(lines)

    @tools.tool("lookup_customer", "Look up this customer's account record")
    async def lookup_customer(args) -> str:
        customer = deps.customers.get(case.customer_email)
        trace.append({"tool": "lookup_customer", "args": {}, "result_summary": case.customer_email})
        if customer is None:
            return "No customer record found for this email address."
        marker = next_marker()
        text = customer.model_dump_json()
        evidence.append(Citation(marker=marker, source_type="tool",
                                 source_id=f"lookup_customer:{customer.email}", snippet=text))
        return f"{marker} {text}"

    return tools
```

- [ ] **Step 5: Write session.py**

```python
from pathlib import Path

from gamelan import Connection, JsonlEventLog, Router, SessionConfig, SessionRunner, run_turn, stdlib
from gamelan.providers.litellm import LiteLLMSource

from csagent.agent.instructions import first_message
from csagent.agent.tools import build_tool_source
from csagent.config import Config
from csagent.deps import Deps
from csagent.models import AgentResult, Case, Citation


def session_log_path(cfg: Config, case_id: str) -> Path:
    return Path(cfg.sessions_dir) / f"{case_id}.jsonl"


def user_message(text: str) -> dict:
    return {"role": "user", "parts": [{"kind": "text", "text": text}], "input_tokens": 0, "output_tokens": 0}


def to_pairs(events) -> list[tuple[str, dict]]:
    """Normalize RunnerEvents to (tag, data) pairs for the JSONL event log."""
    pairs = []
    for e in events:
        if isinstance(e, tuple) and len(e) == 2:
            pairs.append((e[0], e[1]))
        elif hasattr(e, "tag") and hasattr(e, "data"):
            pairs.append((e.tag, e.data))
        else:
            raise TypeError(f"unexpected runner event shape: {type(e)!r}")
    return pairs


def load_or_create_runner(case: Case, router: Router, cfg: Config):
    path = session_log_path(cfg, case.case_id)
    config = SessionConfig(router.topology())
    if path.exists():
        log = JsonlEventLog.open(str(path))
        runner = SessionRunner.replay(stdlib(), config, log.load(), router.source_resolver())
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        log = JsonlEventLog.create(str(path))
        runner = SessionRunner(stdlib(), config, router.source_resolver())
    return runner, log


def extract_last_text(runner: SessionRunner) -> str:
    messages = runner.state.get("messages") or []
    last = messages[-1]
    parts = last["parts"] if isinstance(last, dict) else last.parts
    return "\n".join(p.get("text", "") for p in parts if p.get("kind") == "text").strip()


async def run_agent_turn(case: Case, message: str, deps: Deps, llm_source=None) -> AgentResult:
    trace: list[dict] = []
    evidence: list[Citation] = []
    llm = llm_source or LiteLLMSource(model=f"bedrock/{deps.cfg.bedrock_model_id}")
    tools = build_tool_source(case, deps, trace, evidence)
    router = Router([Connection("llm", llm), Connection("tools", tools)])
    runner, log = load_or_create_runner(case, router, deps.cfg)

    text = first_message(case, message) if case.turn_count == 0 else message
    events = await run_turn(runner, router, [], "LlmResponse", user_message(text))
    for pair in to_pairs(events):
        log.append(pair)

    deps.cases.increment_turn(case.case_id)
    draft = extract_last_text(runner)
    return AgentResult(outcome="draft", draft_body=draft, tool_trace=trace)
```

(`evidence` is unused in the returned result until F3 wires citations —
collected here so the tool code doesn't change later.)

- [ ] **Step 6: Extend deps.py**

Replace the file contents with:

```python
from dataclasses import dataclass
from typing import Any

from csagent.config import Config
from csagent.stores.dynamo import CaseStore, CustomerStore, OrderStore


@dataclass
class Deps:
    cfg: Config
    cases: CaseStore
    customers: CustomerStore
    orders: OrderStore
    retriever: Any  # .search(query, k) -> list[RetrievedChunk]

    @classmethod
    def default(cls) -> "Deps":
        from csagent.retrieval.embedder import TitanEmbedder
        from csagent.retrieval.store import LocalVectorStore

        cfg = Config()
        return cls(
            cfg=cfg,
            cases=CaseStore(cfg),
            customers=CustomerStore(cfg),
            orders=OrderStore(cfg),
            retriever=LocalVectorStore(cfg.vector_db_path, TitanEmbedder(cfg)),
        )
```

- [ ] **Step 7: Run tests to verify they pass**

Run: `pytest tests/test_agent_turn.py tests/test_orchestrator_ingest.py -v`
Expected: all PASS (the ingest test still passes — `Deps.default()` now builds more stores).

If `extract_last_text` or `to_pairs` fail on shape mismatches, inspect the actual objects (`python -c` with a scripted turn, print `type(e)` / the message dict) and adjust those two helpers only.

- [ ] **Step 8: Commit**

```bash
git add src/csagent/agent src/csagent/deps.py tests/test_agent_turn.py
git commit -m "feat: gamelan agent session with case-bound tools and run_agent_turn"
```

---

### Task 6: Wire the agent step into process_inbound + live Bedrock smoke test

**Files:**
- Modify: `src/csagent/workflow/orchestrator.py`
- Test: `tests/test_orchestrator_agent_step.py`
- Test: `tests/test_bedrock_live.py`

**Interfaces:**
- Consumes: `run_agent_turn`, `parse_email`, `step_ingest`.
- Produces: `async step_agent_turn(case: Case, deps: Deps, message: str | None = None, llm_source=None) -> AgentResult` (when `message` is None, it re-reads the raw email from S3 and uses the parsed body — turn 1); `process_inbound(raw_email_key, deps, llm_source=None) -> tuple[Case, AgentResult]` — **breaking change** to F1's return type; F1's ingest test is updated here. F5 adds escalate routing; F7 adds the queue step.

- [ ] **Step 1: Write the failing test**

`tests/test_orchestrator_agent_step.py`:

```python
import pytest

from csagent.deps import Deps
from csagent.ingress.simulator import send_email_fixture
from csagent.workflow.orchestrator import process_inbound
from tests.support import ScriptedLlmSource, text_part

pytestmark = pytest.mark.localstack


async def test_process_inbound_runs_agent_and_returns_result(localstack, tmp_path):
    from csagent.stores.fixtures import seed_all
    seed_all(localstack)
    key = send_email_fixture("fixtures/emails/wismo_shipped.eml")
    deps = Deps.default()
    deps.cfg.sessions_dir = str(tmp_path)
    llm = ScriptedLlmSource(script=[[text_part("Draft reply about O-1001.")]])
    case, result = await process_inbound(key, deps, llm_source=llm)
    assert result.outcome == "draft"
    assert "O-1001" in result.draft_body
    assert deps.cases.get(case.case_id).turn_count == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_orchestrator_agent_step.py -v`
Expected: FAIL — `process_inbound` returns a `Case`, not a tuple / no `llm_source` param.

- [ ] **Step 3: Update orchestrator.py**

Add `step_agent_turn` and update `process_inbound`:

```python
from csagent.agent.session import run_agent_turn
from csagent.models import AgentResult, Case  # extend existing import


async def step_agent_turn(case: Case, deps: Deps, message: str | None = None, llm_source=None) -> AgentResult:
    """Workflow step 2 (PRD §4): run one gamelan turn for this case."""
    if message is None:
        obj = aws_client("s3", deps.cfg).get_object(Bucket=deps.cfg.inbound_bucket, Key=case.raw_email_ref)
        message = parse_email(obj["Body"].read()).body
    return await run_agent_turn(case, message, deps, llm_source=llm_source)


async def process_inbound(raw_email_key: str, deps: Deps, llm_source=None) -> tuple[Case, AgentResult]:
    """Inbound pipeline: ingest → agent turn. (F5 adds escalate routing,
    F7 adds the review-queue step. F10 wraps this in durable execution.)"""
    case = step_ingest(raw_email_key, deps)
    result = await step_agent_turn(case, deps, llm_source=llm_source)
    return case, result
```

Update `tests/test_orchestrator_ingest.py` — the F1 test's call site becomes:

```python
    case, _result = await process_inbound(key, deps, llm_source=NullLlm())
```

with this stub added at the top of that file (no drafting needed to test ingest):

```python
from tests.support import ScriptedLlmSource, text_part


def NullLlm():
    return ScriptedLlmSource(script=[[text_part("ok")]])
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_orchestrator_agent_step.py tests/test_orchestrator_ingest.py -v`
Expected: all PASS

- [ ] **Step 5: Write the live Bedrock smoke test**

`tests/test_bedrock_live.py`:

```python
"""End-to-end with the REAL Bedrock model. Run explicitly:
    pytest -m bedrock tests/test_bedrock_live.py -v
Requires: LocalStack up, fixtures seeded, `python -m csagent.retrieval.build`
run, and dev-account AWS credentials."""
import pytest

from csagent.deps import Deps
from csagent.ingress.simulator import send_email_fixture
from csagent.workflow.orchestrator import process_inbound

pytestmark = [pytest.mark.localstack, pytest.mark.bedrock]


async def test_wismo_draft_mentions_real_order_state(localstack, tmp_path):
    from csagent.stores.fixtures import seed_all
    seed_all(localstack)
    deps = Deps.default()
    deps.cfg.sessions_dir = str(tmp_path)
    key = send_email_fixture("fixtures/emails/wismo_shipped.eml")
    case, result = await process_inbound(key, deps)
    assert result.outcome == "draft"
    assert any(t["tool"] == "lookup_order" for t in result.tool_trace)
    assert "Denver" in result.draft_body or "transit" in result.draft_body.lower()
```

- [ ] **Step 6: Run the live test once**

Run: `pytest -m bedrock tests/test_bedrock_live.py -v`
Expected: PASS (requires dev-account credentials). If LiteLLM raises on the `bedrock/` model string, check `python -c "import litellm"` works and the model ID matches your dev account's enabled models; adjust `BEDROCK_MODEL_ID` env var if your account uses a different Claude inference profile.

- [ ] **Step 7: Commit**

```bash
git add src/csagent/workflow/orchestrator.py tests/test_orchestrator_agent_step.py tests/test_orchestrator_ingest.py tests/test_bedrock_live.py
git commit -m "feat: agent draft step wired into process_inbound"
```
