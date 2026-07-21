# F3 — Grounding & Citations Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every draft carries citations mapping claims to the evidence (KB chunk or tool result) behind them, plus an LLM-judge groundedness score in a guardrail report.

**Architecture:** Tools already register evidence with `[n]` markers (F2). This plan teaches the agent to cite those markers, extracts the cited subset into `AgentResult.citations`, adds a Bedrock `converse` helper, and runs a groundedness judge over the draft + evidence. Judge results seed the `GuardrailReport` (F4 adds deterministic rules to the same report).

**Tech Stack:** Bedrock Converse API (boto3), regex citation extraction.

**Job story (PRD §2, F3):** When a reviewer opens a draft, they see what each claim is grounded in (KB passage or tool result), so they can trust-but-verify in seconds.

**Depends on:** F2.

## Global Constraints

- Python 3.11 (managed by mise); venv at `.venv`; install with `uv pip install -e ".[dev]"`.
- Package layout: src-layout, package `csagent` under `src/csagent/`; tests under `tests/`.
- Models: pydantic v2 `BaseModel`; timestamps ISO-8601 UTC.
- AWS (local): LocalStack at `http://localhost:4566`; LocalStack clients via `csagent.config.aws_client(service)`; Bedrock (real dev account) via `csagent.config.bedrock_client()`.
- Resource names: tables `cs-cases`, `cs-review-items`, `cs-customers`, `cs-orders`; buckets `cs-inbound-emails`, `cs-outbound-archive`; bus `cs-events`.
- Bedrock model IDs from `Config`: `bedrock_model_id` default `us.anthropic.claude-sonnet-4-5-20250929-v1:0`, `embed_model_id` default `amazon.titan-embed-text-v2:0`.
- Gamelan session logs at `./sessions/{case_id}.jsonl`.
- Tests: pytest + pytest-asyncio (`asyncio_mode = "auto"`); markers `localstack` and `bedrock`; default run excludes `bedrock`.
- Citation markers are `[1]`, `[2]`, … assigned in evidence-registration order by `build_tool_source` (F2).
- Commits: conventional commits.
- Durable-execution SDK integration happens ONLY in plan F10.

---

### Task 1: Bedrock converse helper

**Files:**
- Create: `src/csagent/llm.py`
- Test: `tests/test_llm_converse.py`

**Interfaces:**
- Consumes: `bedrock_client`, `Config`.
- Produces: `converse(prompt: str, system: str | None = None, cfg: Config | None = None) -> str` and `converse_json(prompt: str, system: str | None = None, cfg: Config | None = None) -> dict` (parses the model's response as JSON, stripping ``` fences if present). Used by the groundedness/tone judges (F3/F4) and triage (F5). Synchronous boto3 — acceptable for the POC; callers run in async code but these are single blocking calls.

- [ ] **Step 1: Write the failing test (fenced-JSON parsing is the unit-testable part)**

`tests/test_llm_converse.py`:

```python
import pytest

from csagent.llm import _parse_json_reply, converse

pytestmark_live = pytest.mark.bedrock


def test_parse_json_reply_plain():
    assert _parse_json_reply('{"a": 1}') == {"a": 1}


def test_parse_json_reply_fenced():
    assert _parse_json_reply('```json\n{"a": 1}\n```') == {"a": 1}


def test_parse_json_reply_with_prose_raises():
    with pytest.raises(ValueError):
        _parse_json_reply("Sure! Here you go")


@pytest.mark.bedrock
def test_converse_live_roundtrip():
    out = converse("Reply with exactly the word: pong")
    assert "pong" in out.lower()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_llm_converse.py -v`
Expected: FAIL — `ModuleNotFoundError: csagent.llm`

- [ ] **Step 3: Write llm.py**

```python
import json
import re

from csagent.config import Config, bedrock_client


def converse(prompt: str, system: str | None = None, cfg: Config | None = None) -> str:
    cfg = cfg or Config()
    kwargs = {
        "modelId": cfg.bedrock_model_id,
        "messages": [{"role": "user", "content": [{"text": prompt}]}],
        "inferenceConfig": {"maxTokens": 1024, "temperature": 0.0},
    }
    if system:
        kwargs["system"] = [{"text": system}]
    resp = bedrock_client(cfg).converse(**kwargs)
    return resp["output"]["message"]["content"][0]["text"]


def _parse_json_reply(text: str) -> dict:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError as e:
        raise ValueError(f"model reply is not JSON: {text[:200]!r}") from e


def converse_json(prompt: str, system: str | None = None, cfg: Config | None = None) -> dict:
    return _parse_json_reply(converse(prompt, system=system, cfg=cfg))
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_llm_converse.py -v` (3 PASS, live test deselected)
Optionally: `pytest -m bedrock tests/test_llm_converse.py -v` with dev credentials.

- [ ] **Step 5: Commit**

```bash
git add src/csagent/llm.py tests/test_llm_converse.py
git commit -m "feat: Bedrock converse helper with JSON reply parsing"
```

---

### Task 2: Citation protocol and extraction

**Files:**
- Modify: `src/csagent/agent/instructions.py`
- Create: `src/csagent/agent/citations.py`
- Test: `tests/test_citations.py`

**Interfaces:**
- Consumes: `Citation` model, the `[n]` marker convention from `build_tool_source`.
- Produces: `extract_citations(draft: str, evidence: list[Citation]) -> list[Citation]` — the subset of evidence whose markers appear in the draft, in first-appearance order. `INSTRUCTIONS` gains the citation rules (F4/F5 append further sections; keep `INSTRUCTIONS` a single module-level string).

- [ ] **Step 1: Write the failing test**

`tests/test_citations.py`:

```python
from csagent.agent.citations import extract_citations
from csagent.models import Citation


def ev(marker, source_id):
    return Citation(marker=marker, source_type="kb", source_id=source_id, snippet="s")


EVIDENCE = [ev("[1]", "a#0"), ev("[2]", "b#0"), ev("[3]", "c#0")]


def test_extracts_only_cited_markers_in_order_of_appearance():
    draft = "Ships in 5-8 days [2]. Freight is scheduled [1]. Again [2]."
    cited = extract_citations(draft, EVIDENCE)
    assert [c.marker for c in cited] == ["[2]", "[1]"]


def test_no_markers_returns_empty():
    assert extract_citations("No citations here.", EVIDENCE) == []


def test_marker_without_evidence_is_ignored():
    assert [c.marker for c in extract_citations("Made up [9].", EVIDENCE)] == []
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_citations.py -v`
Expected: FAIL — `ModuleNotFoundError: csagent.agent.citations`

- [ ] **Step 3: Write citations.py**

```python
import re

from csagent.models import Citation


def extract_citations(draft: str, evidence: list[Citation]) -> list[Citation]:
    """Evidence entries whose markers appear in the draft, ordered by first
    appearance. Unknown markers (model hallucinated a number) are dropped —
    the citations_present rule (F4) and groundedness judge catch that."""
    by_marker = {c.marker: c for c in evidence}
    seen: list[Citation] = []
    for m in re.findall(r"\[\d+\]", draft):
        c = by_marker.get(m)
        if c is not None and c not in seen:
            seen.append(c)
    return seen
```

- [ ] **Step 4: Add citation rules to instructions.py**

In `INSTRUCTIONS`, insert after the "Never promise refunds..." bullet:

```python
- Tool results are prefixed with evidence markers like [1], [2]. When you
  state a fact taken from a tool result, append its marker to the sentence,
  e.g. "Your order left Denver on July 17 [2]." Every factual sentence
  needs at least one marker. Do not invent markers.
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `pytest tests/test_citations.py tests/test_agent_turn.py -v`
Expected: all PASS

- [ ] **Step 6: Commit**

```bash
git add src/csagent/agent/citations.py src/csagent/agent/instructions.py tests/test_citations.py
git commit -m "feat: citation marker protocol and extraction"
```

---

### Task 3: Groundedness judge and guardrail report assembly

**Files:**
- Create: `src/csagent/guardrails/__init__.py` (empty)
- Create: `src/csagent/guardrails/judge.py`
- Create: `src/csagent/guardrails/report.py`
- Modify: `src/csagent/agent/session.py` (wire into `run_agent_turn`)
- Test: `tests/test_judge_and_report.py`

**Interfaces:**
- Consumes: `converse_json`, `GuardrailCheckResult`, `GuardrailReport`, `Citation`, `extract_citations`.
- Produces:
  - `judge_groundedness(draft: str, evidence: list[Citation], cfg: Config | None = None) -> GuardrailCheckResult` — name `"groundedness"`, `score` in [0,1], `passed = score >= 0.8 and no unsupported claims`, `details` lists unsupported claims.
  - `assemble_report(results: list[GuardrailCheckResult]) -> GuardrailReport` — `needs_attention = any(not r.passed)`.
  - `run_agent_turn` gains keyword param `judge_fn=None` (callable `(draft, evidence) -> GuardrailCheckResult`; defaults to the real `judge_groundedness`) and now returns `AgentResult` with `citations` and `guardrail_report` populated. F4 extends the same wiring with rule results.

- [ ] **Step 1: Write the failing test**

`tests/test_judge_and_report.py`:

```python
from unittest.mock import patch

from csagent.guardrails.judge import judge_groundedness
from csagent.guardrails.report import assemble_report
from csagent.models import Citation, GuardrailCheckResult

EVIDENCE = [Citation(marker="[1]", source_type="tool", source_id="lookup_order:O-1001",
                     snippet='{"order_id": "O-1001", "status": "shipped"}')]


def test_judge_passes_grounded_draft():
    with patch("csagent.guardrails.judge.converse_json",
               return_value={"score": 0.95, "unsupported_claims": []}):
        r = judge_groundedness("Your order O-1001 shipped [1].", EVIDENCE)
    assert r.name == "groundedness" and r.passed and r.score == 0.95


def test_judge_fails_on_unsupported_claims():
    with patch("csagent.guardrails.judge.converse_json",
               return_value={"score": 0.4, "unsupported_claims": ["arrives tomorrow"]}):
        r = judge_groundedness("It arrives tomorrow.", EVIDENCE)
    assert not r.passed and "arrives tomorrow" in r.details


def test_judge_survives_malformed_model_reply():
    with patch("csagent.guardrails.judge.converse_json", side_effect=ValueError("not json")):
        r = judge_groundedness("anything", EVIDENCE)
    assert not r.passed and r.score is None and "judge error" in r.details


def test_assemble_report_flags_attention():
    ok = GuardrailCheckResult(name="a", passed=True)
    bad = GuardrailCheckResult(name="b", passed=False)
    assert assemble_report([ok]).needs_attention is False
    assert assemble_report([ok, bad]).needs_attention is True
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_judge_and_report.py -v`
Expected: FAIL — `ModuleNotFoundError: csagent.guardrails.judge`

- [ ] **Step 3: Write judge.py**

```python
from csagent.config import Config
from csagent.llm import converse_json
from csagent.models import Citation, GuardrailCheckResult

JUDGE_SYSTEM = "You are a strict fact-checking judge. Reply with JSON only."

JUDGE_PROMPT = """\
A customer-service draft reply must only contain factual claims supported by
the evidence below.

EVIDENCE (each item has a marker):
{evidence}

DRAFT:
{draft}

Evaluate every factual claim in the draft (order details, dates, policies,
promised actions). Politeness and sign-offs are not claims. Reply with JSON:
{{"score": <0..1 fraction of claims fully supported>,
  "unsupported_claims": ["<verbatim claim>", ...]}}
"""


def judge_groundedness(draft: str, evidence: list[Citation], cfg: Config | None = None) -> GuardrailCheckResult:
    ev_text = "\n".join(f"{c.marker} ({c.source_id}) {c.snippet}" for c in evidence) or "(no evidence gathered)"
    try:
        verdict = converse_json(JUDGE_PROMPT.format(evidence=ev_text, draft=draft),
                                system=JUDGE_SYSTEM, cfg=cfg)
        score = float(verdict.get("score", 0.0))
        unsupported = list(verdict.get("unsupported_claims", []))
        return GuardrailCheckResult(
            name="groundedness",
            passed=score >= 0.8 and not unsupported,
            score=score,
            details="; ".join(unsupported),
        )
    except (ValueError, TypeError) as e:
        # Judge failure must flag, never crash the pipeline or silently pass.
        return GuardrailCheckResult(name="groundedness", passed=False, score=None,
                                    details=f"judge error: {e}")
```

- [ ] **Step 4: Write report.py**

```python
from csagent.models import GuardrailCheckResult, GuardrailReport


def assemble_report(results: list[GuardrailCheckResult]) -> GuardrailReport:
    return GuardrailReport(results=results, needs_attention=any(not r.passed for r in results))
```

- [ ] **Step 5: Wire into run_agent_turn**

In `src/csagent/agent/session.py`, add imports:

```python
from csagent.agent.citations import extract_citations
from csagent.guardrails.judge import judge_groundedness
from csagent.guardrails.report import assemble_report
```

Change the signature and tail of `run_agent_turn`:

```python
async def run_agent_turn(case: Case, message: str, deps: Deps, llm_source=None, judge_fn=None) -> AgentResult:
    ...  # body unchanged through log persistence
    deps.cases.increment_turn(case.case_id)
    draft = extract_last_text(runner)
    citations = extract_citations(draft, evidence)
    judge = judge_fn or (lambda d, ev: judge_groundedness(d, ev, deps.cfg))
    report = assemble_report([judge(draft, evidence)])
    return AgentResult(outcome="draft", draft_body=draft, citations=citations,
                       guardrail_report=report, tool_trace=trace)
```

Update `tests/test_agent_turn.py`: both tests pass a stub judge so unit runs stay offline —

```python
def fake_judge(draft, evidence):
    from csagent.models import GuardrailCheckResult
    return GuardrailCheckResult(name="groundedness", passed=True, score=1.0)
```

and add `judge_fn=fake_judge` to each `run_agent_turn(...)` call. Extend `test_agent_uses_tools_and_drafts` — the scripted draft becomes `"Your walnut side table shipped via UPS and was last seen in Denver [1]."` and assert:

```python
    assert [c.marker for c in result.citations] == ["[1]"]
    assert result.citations[0].source_id == "lookup_order:O-1001"
    assert result.guardrail_report.needs_attention is False
```

Also thread `judge_fn` through `step_agent_turn` and `process_inbound` in `src/csagent/workflow/orchestrator.py` (add `judge_fn=None` keyword to both, pass it down), and pass a stub judge in `tests/test_orchestrator_agent_step.py` and `tests/test_orchestrator_ingest.py`.

- [ ] **Step 6: Run tests to verify they pass**

Run: `pytest tests/test_judge_and_report.py tests/test_agent_turn.py tests/test_orchestrator_agent_step.py -v`
Expected: all PASS

- [ ] **Step 7: Live check (optional but recommended)**

Run: `pytest -m bedrock tests/test_bedrock_live.py -v`
Add to that test: `assert result.citations`, `assert result.guardrail_report.results[0].name == "groundedness"`.

- [ ] **Step 8: Commit**

```bash
git add src/csagent/guardrails src/csagent/agent/session.py src/csagent/workflow/orchestrator.py tests/
git commit -m "feat: groundedness judge and guardrail report on every draft"
```
