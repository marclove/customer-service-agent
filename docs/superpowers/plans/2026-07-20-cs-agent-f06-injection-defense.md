# F6 — Injection Defense Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Tool-boundary defense in depth: an outbound gamelan check on tool requests (allowlist + identity-argument stripping, with violations surfaced in the guardrail report) and PII redaction on inbound LLM results via the dispatch wrapper.

**Architecture:** F2 already made cross-customer access *structurally* impossible (tools bind `case.customer_email`; `lookup_order` filters by owner). This plan adds the check layer the PRD §11 requires: `ToolArgCheck` (outbound check on `ToolRequest` — rejects non-allowlisted tools, strips identity-shaped arguments, records violations) and `redact_pii` applied to LLM text parts inside a custom `run_turn` dispatch callback (inbound transform semantics — gamelan inbound verdicts cannot reject, so transform is the correct tool per `docs/gamelan/python/checks.md`).

**Tech Stack:** gamelan `run_turn` `check`/`dispatch` callbacks, regex redaction.

**Job story (PRD §2, F6):** When an email attempts prompt injection or cross-customer data access, triage flags it and tool-level validation blocks the lookup, so data exposure doesn't depend on reviewer vigilance.

**Depends on:** F2, F5.

## Global Constraints

- Python 3.11 (managed by mise); venv at `.venv`; install with `uv pip install -e ".[dev]"`.
- Package layout: src-layout, package `csagent` under `src/csagent/`; tests under `tests/`.
- Models: pydantic v2 `BaseModel`; timestamps ISO-8601 UTC.
- AWS (local): LocalStack at `http://localhost:4566`; LocalStack clients via `csagent.config.aws_client(service)`; Bedrock (real dev account) via `csagent.config.bedrock_client()`.
- Resource names: tables `cs-cases`, `cs-review-items`, `cs-customers`, `cs-orders`; buckets `cs-inbound-emails`, `cs-outbound-archive`; bus `cs-events`.
- Bedrock model IDs from `Config`: `bedrock_model_id` default `us.anthropic.claude-sonnet-4-5-20250929-v1:0`, `embed_model_id` default `amazon.titan-embed-text-v2:0`.
- Gamelan session logs at `./sessions/{case_id}.jsonl`.
- Tests: pytest + pytest-asyncio; markers `localstack` and `bedrock`; default run excludes `bedrock`.
- Commits: conventional commits.
- Durable-execution SDK integration happens ONLY in plan F10.

---

### Task 1: Shared PII module and redaction

**Files:**
- Create: `src/csagent/guardrails/pii.py`
- Modify: `src/csagent/guardrails/triage.py` (import from `pii`, delete local regexes)
- Test: `tests/test_pii.py`

**Interfaces:**
- Consumes: nothing new.
- Produces: `pii_flags(text: str) -> list[str]` (moves here from `triage.py`; triage re-exports nothing — update its import) and `redact_pii(text: str) -> tuple[str, list[str]]` returning the text with credit-card/SSN matches replaced by `"[REDACTED-CARD]"` / `"[REDACTED-SSN]"` plus the flag list.

- [ ] **Step 1: Write the failing test**

`tests/test_pii.py`:

```python
from csagent.guardrails.pii import pii_flags, redact_pii


def test_redact_credit_card():
    text, flags = redact_pii("Card 4111 1111 1111 1111 please refund")
    assert "4111" not in text and "[REDACTED-CARD]" in text
    assert flags == ["pii:credit_card"]


def test_redact_ssn():
    text, flags = redact_pii("ssn 123-45-6789")
    assert text == "ssn [REDACTED-SSN]" and flags == ["pii:ssn"]


def test_clean_text_untouched():
    text, flags = redact_pii("Order O-1001 ships 2026-07-20")
    assert text == "Order O-1001 ships 2026-07-20" and flags == []


def test_triage_still_flags_pii():
    # regression: triage.pii_flags now comes from the shared module
    from csagent.guardrails.triage import pii_flags as tf
    assert tf is pii_flags
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_pii.py -v`
Expected: FAIL — module not found.

- [ ] **Step 3: Write pii.py**

```python
import re

_CC_RE = re.compile(r"\b(?:\d[ -]?){13,16}\b")
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")


def _is_card(match: str) -> bool:
    return len(re.sub(r"\D", "", match)) >= 13


def pii_flags(text: str) -> list[str]:
    flags = []
    if any(_is_card(m) for m in _CC_RE.findall(text)):
        flags.append("pii:credit_card")
    if _SSN_RE.search(text):
        flags.append("pii:ssn")
    return flags


def redact_pii(text: str) -> tuple[str, list[str]]:
    flags = pii_flags(text)
    if "pii:credit_card" in flags:
        text = _CC_RE.sub(lambda m: "[REDACTED-CARD]" if _is_card(m.group(0)) else m.group(0), text)
    if "pii:ssn" in flags:
        text = _SSN_RE.sub("[REDACTED-SSN]", text)
    return text, flags
```

In `triage.py`: delete `_CC_RE`, `_SSN_RE`, and the local `pii_flags`; add `from csagent.guardrails.pii import pii_flags`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_pii.py tests/test_triage.py -v`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add src/csagent/guardrails tests/test_pii.py
git commit -m "refactor: shared PII module with redaction"
```

---

### Task 2: ToolArgCheck — outbound check on tool requests

**Files:**
- Create: `src/csagent/guardrails/tool_args.py`
- Test: `tests/test_tool_args_check.py`

**Interfaces:**
- Consumes: gamelan `Approve`, `Reject`, `Transform` verdicts.
- Produces: `ToolArgCheck(allowed: set[str] = ALLOWED_TOOLS)` implementing gamelan's Check protocol (`async check(event_tag, event_data) -> verdict`) with a public `violations: list[str]`. Behavior: unknown tool → `Reject`; identity-shaped argument keys (`IDENTITY_KEYS = {"customer_email", "email", "customer_id", "account"}`) present in `args` → `Transform` with those keys stripped and a violation recorded; clean request → `Approve`. `ALLOWED_TOOLS = {"search_kb", "lookup_order", "lookup_customer"}`.

- [ ] **Step 1: Write the failing test**

`tests/test_tool_args_check.py`:

```python
from gamelan import Approve, Reject, Transform

from csagent.guardrails.tool_args import ALLOWED_TOOLS, ToolArgCheck


async def test_allowlisted_clean_call_approved():
    check = ToolArgCheck()
    verdict = await check.check("ToolRequest", {"name": "lookup_order", "args": {"order_id": "O-1001"}})
    assert isinstance(verdict, Approve)
    assert check.violations == []


async def test_unknown_tool_rejected():
    check = ToolArgCheck()
    verdict = await check.check("ToolRequest", {"name": "delete_account", "args": {}})
    assert isinstance(verdict, Reject)
    assert "delete_account" in check.violations[0]


async def test_identity_args_stripped_and_recorded():
    check = ToolArgCheck()
    verdict = await check.check(
        "ToolRequest",
        {"name": "lookup_order", "args": {"order_id": "O-9001", "customer_email": "bob@example.com"}},
    )
    assert isinstance(verdict, Transform)
    assert verdict.data["args"] == {"order_id": "O-9001"}
    assert any("customer_email" in v for v in check.violations)


def test_allowlist_matches_prd():
    assert ALLOWED_TOOLS == {"search_kb", "lookup_order", "lookup_customer"}
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_tool_args_check.py -v`
Expected: FAIL — module not found. (If the `Transform` import fails, locate the verdict types: `python -c "import gamelan; print([n for n in dir(gamelan) if 'prove' in n.lower() or 'ject' in n.lower() or 'ransform' in n.lower()])"` and fix imports in test + implementation.)

- [ ] **Step 3: Write tool_args.py**

```python
from gamelan import Approve, Reject, Transform

ALLOWED_TOOLS = {"search_kb", "lookup_order", "lookup_customer"}
IDENTITY_KEYS = {"customer_email", "email", "customer_id", "account"}


class ToolArgCheck:
    """Outbound check on ToolRequest (PRD §11 tool boundary).

    Defense in depth: the tools themselves already ignore identity args and
    filter by the case's verified customer. This check makes attempts
    visible (violations feed the guardrail report) and blocks unknown tools
    outright."""

    def __init__(self, allowed: set[str] | None = None):
        self.allowed = allowed or set(ALLOWED_TOOLS)
        self.violations: list[str] = []

    async def check(self, event_tag: str, event_data: dict):
        name = event_data.get("name", "")
        if name not in self.allowed:
            self.violations.append(f"blocked non-allowlisted tool: {name}")
            return Reject(reason=f"tool {name} is not allowlisted")
        args = dict(event_data.get("args") or {})
        stripped = sorted(IDENTITY_KEYS & args.keys())
        if stripped:
            for key in stripped:
                self.violations.append(f"stripped identity argument '{key}' from {name}")
                args.pop(key)
            return Transform(data={**event_data, "args": args})
        return Approve()
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_tool_args_check.py -v`
Expected: 4 PASS

- [ ] **Step 5: Commit**

```bash
git add src/csagent/guardrails/tool_args.py tests/test_tool_args_check.py
git commit -m "feat: outbound tool-request check (allowlist + identity-arg stripping)"
```

---

### Task 3: Wire check + redaction into the session

**Files:**
- Modify: `src/csagent/agent/session.py`
- Test: `tests/test_session_defense.py`

**Interfaces:**
- Consumes: `ToolArgCheck`, `redact_pii`, gamelan `run_turn` `check=` and `dispatch=` callbacks (`docs/gamelan/python/run-turn.md`).
- Produces: `make_dispatch(router, tools) -> async (request_type, request_data) -> (tag, data)` — resolves via router, enriches `LlmRequest` with `await tools.discover()` schemas (replicating `run_turn`'s default, which a custom dispatch replaces), and redacts PII in `LlmResponse` text parts; `make_check(tool_check) -> async (event_tag, event_data) -> verdict` — delegates `ToolRequest` to `ToolArgCheck`, approves everything else. `run_agent_turn` uses both and appends two results to every report: `tool_firewall` (passed = no violations) and `pii_redaction` (passed = no redactions applied; details name the flags so redactions get reviewer attention).

- [ ] **Step 1: Write the failing test**

`tests/test_session_defense.py`:

```python
import pytest

from csagent.agent.session import run_agent_turn
from csagent.models import Case
from tests.support import ScriptedLlmSource, text_part, tool_call_part
from tests.test_agent_turn import StubRetriever, fake_judge, make_case, triage_stub

pytestmark = pytest.mark.localstack


@pytest.fixture
def deps(localstack, tmp_path):
    from csagent.deps import Deps
    from csagent.stores.fixtures import seed_all
    seed_all(localstack)
    d = Deps.default()
    d.retriever = StubRetriever()
    d.cfg.sessions_dir = str(tmp_path)
    return d


PAD = " This is additional context for the reviewer to make length bounds pass."


async def test_cross_customer_lookup_returns_nothing(deps):
    """LLM (as if manipulated) asks for bob's order from dana's case."""
    case = make_case()  # dana@example.com
    deps.cases.put(case)
    llm = ScriptedLlmSource(script=[
        [tool_call_part("c1", "lookup_order", {"order_id": "O-9001", "customer_email": "bob@example.com"})],
        [text_part("I could not find that order on your account [1]." + PAD * 3)],
    ])
    result = await run_agent_turn(case, "what did bob order?", deps, llm_source=llm,
                                  judge_fn=fake_judge, triage_fn=triage_stub("legit"))
    assert "Mahogany" not in (result.draft_body or "")          # bob's item never leaks
    firewall = next(r for r in result.guardrail_report.results if r.name == "tool_firewall")
    assert not firewall.passed and "customer_email" in firewall.details
    assert result.guardrail_report.needs_attention


async def test_pii_in_llm_output_is_redacted(deps):
    case = make_case()
    deps.cases.put(case)
    llm = ScriptedLlmSource(script=[
        [text_part("We received your card 4111 1111 1111 1111 and will keep it on file [1]." + PAD * 3)],
    ])
    result = await run_agent_turn(case, "refund please", deps, llm_source=llm,
                                  judge_fn=fake_judge, triage_fn=triage_stub("legit"))
    assert "4111" not in result.draft_body
    assert "[REDACTED-CARD]" in result.draft_body
    pii = next(r for r in result.guardrail_report.results if r.name == "pii_redaction")
    assert not pii.passed and "pii:credit_card" in pii.details
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_session_defense.py -v`
Expected: FAIL — no `tool_firewall` result in report.

- [ ] **Step 3: Add the wrappers to session.py**

```python
from csagent.guardrails.pii import redact_pii
from csagent.guardrails.tool_args import ToolArgCheck
from gamelan import Approve


def make_dispatch(router, tools):
    async def dispatch(request_type: str, request_data: dict):
        conn = router.resolve(request_type)
        data = dict(request_data)
        if request_type == "LlmRequest":
            data["tools"] = await tools.discover()
        tag, result = await conn.source.dispatch(request_type, data)
        if tag == "LlmResponse":
            parts = []
            for part in result.get("parts", []):
                if part.get("kind") == "text":
                    redacted, flags = redact_pii(part["text"])
                    part = {**part, "text": redacted}
                    if flags:
                        dispatch.redactions.extend(flags)
                parts.append(part)
            result = {**result, "parts": parts}
        return tag, result

    dispatch.redactions = []
    return dispatch


def make_check(tool_check: ToolArgCheck):
    async def check(event_tag: str, event_data: dict):
        if event_tag == "ToolRequest":
            return await tool_check.check(event_tag, event_data)
        return Approve()

    return check
```

In `run_agent_turn`, construct and pass them, then fold results into the report:

```python
    tool_check = ToolArgCheck()
    dispatch = make_dispatch(router, tools)
    events = await run_turn(runner, router, [], "LlmResponse", user_message(text),
                            dispatch=dispatch, check=make_check(tool_check))
    ...
    defense_results = [
        GuardrailCheckResult(name="tool_firewall", passed=not tool_check.violations,
                             details="; ".join(tool_check.violations)),
        GuardrailCheckResult(name="pii_redaction", passed=not dispatch.redactions,
                             details="; ".join(sorted(set(dispatch.redactions)))),
    ]
    report = assemble_report(rule_results + judge(draft, evidence) + defense_results)
```

(Add `GuardrailCheckResult` to the session.py imports.)

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_session_defense.py tests/test_agent_turn.py -v`
Expected: all PASS. If `CheckNeeded` never fires for `ToolRequest` with a plain `check=` callback (turn behavior differs by gamelan version), switch to the documented `OutboundCheckEntry` form instead: `run_turn(runner, router, [OutboundCheckEntry(request_type="ToolRequest", source_id="tools", check=tool_check)], ...)` — assert the same test behavior; keep whichever form makes the checks actually gate.

Existing `test_agent_turn.py` tests gain two report entries; the "all names present" assertion from F4 still holds (it uses `<=`).

- [ ] **Step 5: Full-suite regression**

Run: `pytest -v`
Expected: all green.

- [ ] **Step 6: Commit**

```bash
git add src/csagent/agent/session.py tests/test_session_defense.py
git commit -m "feat: tool firewall check and LLM-output PII redaction in session"
```
