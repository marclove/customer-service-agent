# F11 — Observability Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One trace per case spanning workflow stages and the gamelan session (agent/LLM/tool/check spans), plus a per-case metrics JSONL that feeds the PRD §10 table.

**Architecture:** Three layers per PRD §9: (1) gamelan's OTel `TurnHook` (`configure_tracing`) auto-instruments LLM/tool dispatches; (2) `stage_span` context managers wrap orchestrator steps, with the root span's W3C `traceparent` stored on `Case.trace_context` so `process_decision` (a separate process — the review UI) continues the same trace; (3) `record_case_metrics` appends JSONL events. Collector: Jaeger all-in-one in docker-compose (OTLP :4318).

**Tech Stack:** `gamelan[otel]`, `opentelemetry-sdk`, Jaeger.

**Job story (PRD §2, F11):** When an engineer investigates a case, a single trace covers ingest → agent (LLM/tool/check spans) → review wait → send, so debugging doesn't require log archaeology.

**Depends on:** F1–F9 (F10 optional; the durable wrapper inherits spans from the step functions).

## Global Constraints

- Python 3.11 (managed by mise); venv at `.venv`; install with `uv pip install -e ".[dev]"`.
- Package layout: src-layout, package `csagent` under `src/csagent/`; tests under `tests/`.
- AWS (local): LocalStack at `http://localhost:4566`; clients via `csagent.config.aws_client` / `csagent.config.bedrock_client`.
- Gamelan session logs at `./sessions/{case_id}.jsonl`; metrics at `./data/metrics.jsonl`.
- Tests: pytest + pytest-asyncio; markers `localstack` and `bedrock`; default run excludes `bedrock`.
- OTLP endpoint default `http://localhost:4318`; service name `cs-agent`.
- Commits: conventional commits.
- Durable-execution SDK integration happens ONLY in plan F10.

---

### Task 1: Tracing module and Jaeger

**Files:**
- Modify: `pyproject.toml` (dependencies: change gamelan extra to `gamelan[litellm,otel]`; add `opentelemetry-sdk>=1.25`, `opentelemetry-exporter-otlp-proto-http>=1.25`)
- Modify: `docker-compose.yml` (add Jaeger)
- Create: `src/csagent/observability/__init__.py` (empty)
- Create: `src/csagent/observability/tracing.py`
- Test: `tests/test_tracing.py`

**Interfaces:**
- Consumes: `gamelan.otel.configure_tracing`, OTel propagation API.
- Produces:
  - `configure(service_name: str = "cs-agent", endpoint: str | None = None) -> None` — idempotent; sets up gamelan's OTel hook + our tracer. No-op safe when called twice.
  - `turn_hooks() -> list` — `[gamelan hook]` after `configure()`, `[]` before (so tests run untraced with zero setup).
  - `stage_span(name: str, case_id: str)` — context manager; span attrs `case.id`, `stage`.
  - `inject_context() -> dict[str, str]` / `extraction: context_from(carrier: dict) -> Context` — W3C traceparent carrier helpers for `Case.trace_context`.

- [ ] **Step 1: Add Jaeger to docker-compose.yml**

```yaml
  jaeger:
    image: jaegertracing/all-in-one:latest
    ports:
      - "16686:16686"   # UI
      - "4318:4318"     # OTLP HTTP
```

- [ ] **Step 2: Write the failing test**

`tests/test_tracing.py`:

```python
from opentelemetry import trace

from csagent.observability import tracing


def test_unconfigured_is_inert():
    tracing._reset_for_tests()
    assert tracing.turn_hooks() == []
    with tracing.stage_span("ingest", "C-1"):   # must not raise
        pass


def test_configure_produces_hook_and_spans():
    tracing._reset_for_tests()
    tracing.configure(service_name="cs-agent-test")
    assert len(tracing.turn_hooks()) == 1
    with tracing.stage_span("agent_turn", "C-2"):
        span = trace.get_current_span()
        assert span.is_recording()


def test_context_roundtrip():
    tracing._reset_for_tests()
    tracing.configure(service_name="cs-agent-test")
    with tracing.stage_span("ingest", "C-3"):
        carrier = tracing.inject_context()
    assert "traceparent" in carrier
    ctx = tracing.context_from(carrier)
    assert ctx is not None


def test_configure_is_idempotent():
    tracing._reset_for_tests()
    tracing.configure()
    tracing.configure()
    assert len(tracing.turn_hooks()) == 1
```

- [ ] **Step 3: Run test to verify it fails**

Run: `uv pip install -e ".[dev]" && pytest tests/test_tracing.py -v`
Expected: FAIL — module not found.

- [ ] **Step 4: Write tracing.py**

```python
from contextlib import contextmanager

from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.propagate import extract, inject

_HOOK = None
_TRACER = None


def configure(service_name: str = "cs-agent", endpoint: str | None = None) -> None:
    """Idempotent OTel setup. gamelan's configure_tracing registers the global
    TracerProvider; our stage spans use the same provider so workflow and
    session spans share one trace."""
    global _HOOK, _TRACER
    if _HOOK is not None:
        return
    from gamelan.otel import configure_tracing

    _HOOK = configure_tracing(service_name=service_name, endpoint=endpoint,
                              capture_content=True, agent_name="cs-agent")
    _TRACER = trace.get_tracer("csagent")


def turn_hooks() -> list:
    return [_HOOK] if _HOOK is not None else []


@contextmanager
def stage_span(name: str, case_id: str):
    if _TRACER is None:
        yield None
        return
    with _TRACER.start_as_current_span(name, attributes={"case.id": case_id, "stage": name}) as span:
        yield span


def inject_context() -> dict[str, str]:
    carrier: dict[str, str] = {}
    inject(carrier)
    return carrier


def context_from(carrier: dict):
    return extract(carrier) if carrier else otel_context.get_current()


def _reset_for_tests() -> None:
    global _HOOK, _TRACER
    _HOOK = None
    _TRACER = None
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `pytest tests/test_tracing.py -v`
Expected: 4 PASS (spans export nowhere if Jaeger is down — the OTLP exporter buffers/drops; that's fine for tests).

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml docker-compose.yml src/csagent/observability tests/test_tracing.py
git commit -m "feat: OTel tracing module and Jaeger collector"
```

---

### Task 2: Wire spans through session and orchestrator; metrics JSONL

**Files:**
- Modify: `src/csagent/agent/session.py` (pass `hooks=turn_hooks()` to `run_turn`)
- Modify: `src/csagent/workflow/orchestrator.py` (stage spans, trace context on Case, metrics calls)
- Create: `src/csagent/observability/metrics.py`
- Test: `tests/test_metrics.py`

**Interfaces:**
- Consumes: Task 1 API; `Case.trace_context` (field exists since F1).
- Produces:
  - `record_case_metrics(case_id: str, event: str, cfg: Config | None = None, **fields) -> None` — appends `{"case_id", "event", "ts", **fields}` to `./data/metrics.jsonl` (`metrics_path` on `Config`, default `./data/metrics.jsonl` — add the field).
  - `process_inbound` under a root `case` span: stores `inject_context()` in `case.trace_context` at ingest; child spans `ingest`, `agent_turn`, `queue`; on queue writes metrics event `queued` with `latency_s` (ingest→queued wall time), `flags`, `needs_attention`, `outcome`, `turn_count`.
  - `process_decision` resumes the trace via `context_from(case.trace_context)` and `otel_context.attach`; spans `decision`, `send`/`redraft`; writes metrics event `decided` with `decision`, `edit_distance`, `turn_count`.
  - `run_agent_turn` passes `hooks=turn_hooks()` into `run_turn` so LLM/tool spans nest under `agent_turn`.

- [ ] **Step 1: Write the failing test**

`tests/test_metrics.py`:

```python
import json

import pytest

from csagent.observability.metrics import record_case_metrics
from csagent.workflow.orchestrator import process_decision
from tests.test_review_queue import deps, legit, queue_one

pytestmark = pytest.mark.localstack


def test_record_appends_jsonl(tmp_path, deps):
    deps.cfg.metrics_path = str(tmp_path / "m.jsonl")
    record_case_metrics("C-1", "queued", cfg=deps.cfg, latency_s=1.25, flags=[])
    record_case_metrics("C-1", "decided", cfg=deps.cfg, decision="approve")
    lines = [json.loads(l) for l in open(deps.cfg.metrics_path)]
    assert [l["event"] for l in lines] == ["queued", "decided"]
    assert lines[0]["latency_s"] == 1.25 and "ts" in lines[0]


async def test_pipeline_emits_metrics_events(tmp_path, deps):
    deps.cfg.metrics_path = str(tmp_path / "m.jsonl")
    case, _ = await queue_one(deps)
    await process_decision(case.case_id, "approve", deps)
    events = [json.loads(l) for l in open(deps.cfg.metrics_path)]
    by_event = {e["event"]: e for e in events if e["case_id"] == case.case_id}
    assert "queued" in by_event and "decided" in by_event
    assert by_event["queued"]["outcome"] == "draft"
    assert by_event["decided"]["decision"] == "approve"
    assert by_event["decided"]["edit_distance"] == 0.0


async def test_trace_context_stored_on_case(deps):
    from csagent.observability import tracing
    tracing.configure(service_name="cs-agent-test")
    case, _ = await queue_one(deps)
    assert "traceparent" in deps.cases.get(case.case_id).trace_context
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_metrics.py -v`
Expected: FAIL — no `metrics_path` on Config / module not found.

- [ ] **Step 3: Implement**

Add to `Config`: `metrics_path: str = "./data/metrics.jsonl"`.

`observability/metrics.py`:

```python
import json
from pathlib import Path

from csagent.config import Config
from csagent.models import now_iso


def record_case_metrics(case_id: str, event: str, cfg: Config | None = None, **fields) -> None:
    cfg = cfg or Config()
    path = Path(cfg.metrics_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps({"case_id": case_id, "event": event, "ts": now_iso(), **fields}) + "\n")
```

Orchestrator wiring (shape — merge into the existing functions):

```python
import time

from opentelemetry import context as otel_context

from csagent.observability.metrics import record_case_metrics
from csagent.observability.tracing import context_from, inject_context, stage_span


async def process_inbound(raw_email_key, deps, llm_source=None, judge_fn=None, triage_fn=None):
    started = time.monotonic()
    with stage_span("case", raw_email_key):
        with stage_span("ingest", raw_email_key):
            case = step_ingest(raw_email_key, deps)
        case.trace_context = inject_context()
        deps.cases.put(case)
        with stage_span("agent_turn", case.case_id):
            result = await step_agent_turn(case, deps, llm_source=llm_source,
                                           judge_fn=judge_fn, triage_fn=triage_fn)
        if result.outcome == "escalate":
            deps.cases.set_status(case.case_id, "manual")
            record_case_metrics(case.case_id, "queued", cfg=deps.cfg, outcome="escalate",
                                latency_s=round(time.monotonic() - started, 3),
                                flags=result.triage.flags if result.triage else [])
            return case, result
        with stage_span("queue", case.case_id):
            item = step_queue(case, result, deps)
        record_case_metrics(case.case_id, "queued", cfg=deps.cfg, outcome="draft",
                            latency_s=round(time.monotonic() - started, 3),
                            flags=item.flags, needs_attention=result.guardrail_report.needs_attention,
                            turn_count=deps.cases.get(case.case_id).turn_count)
        return case, result
```

In `process_decision`, before the routing branches:

```python
    case = deps.cases.get(case_id)
    token_ctx = otel_context.attach(context_from(case.trace_context))
    try:
        with stage_span("decision", case_id):
            ...  # existing body (record_decision + branches, each branch in its own stage_span("send"/"redraft"))
        item = deps.reviews.get(case_id)
        record_case_metrics(case_id, "decided", cfg=deps.cfg, decision=decision,
                            edit_distance=item.edit_distance,
                            turn_count=deps.cases.get(case_id).turn_count)
        return deps.cases.get(case_id)
    finally:
        otel_context.detach(token_ctx)
```

In `session.py`: `from csagent.observability.tracing import turn_hooks` and add `hooks=turn_hooks()` to the `run_turn` call.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_metrics.py -v && pytest -v`
Expected: metrics tests PASS; full suite green.

- [ ] **Step 5: See one full trace in Jaeger (manual)**

```bash
docker compose up -d
python -c "from csagent.observability.tracing import configure; configure()"  # sanity import
```

Run the F9 Task 3 Step 5 demo commands but call `tracing.configure()` first in the python snippet, approve in the UI (UI process must also call `configure()` — add it in `create_app` guarded by env var `CSAGENT_TRACING=1`), then open http://localhost:16686 → service `cs-agent` → confirm one trace: `case` → `ingest`/`agent_turn` (with `chat` + `execute_tool` children) → `queue`, and a second trace segment `decision` → `send` linked by the same trace id.

Add to `create_app` in `review_ui/app.py`:

```python
import os
if os.environ.get("CSAGENT_TRACING") == "1":
    from csagent.observability.tracing import configure
    configure()
```

- [ ] **Step 6: Commit**

```bash
git add src/csagent tests/test_metrics.py
git commit -m "feat: end-to-end trace per case and metrics JSONL"
```
