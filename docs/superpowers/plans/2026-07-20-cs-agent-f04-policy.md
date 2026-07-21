# F4 — Policy Compliance Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Policy questions get policy-grounded answers: the policy corpus, deterministic output rules (no promises beyond policy, citations present, length, competitors, language), a tone judge, and the full guardrail report on every draft.

**Architecture:** Corpus part 2 adds the policy docs the gold set anchors to. `output_rules.run_output_rules` produces deterministic `GuardrailCheckResult`s; `judge_tone` scores against the tone guide. Both merge into the report assembled in `run_agent_turn` (F3).

**Tech Stack:** regex rules, Bedrock converse (tone judge).

**Job story (PRD §2, F4):** When a customer asks for something policy doesn't allow, the draft explains the policy with a citation rather than improvising an exception, so responses stay consistent and compliant.

**Depends on:** F3.

## Global Constraints

- Python 3.11 (managed by mise); venv at `.venv`; install with `uv pip install -e ".[dev]"`.
- Package layout: src-layout, package `csagent` under `src/csagent/`; tests under `tests/`.
- Models: pydantic v2 `BaseModel`; timestamps ISO-8601 UTC.
- AWS (local): LocalStack at `http://localhost:4566`; LocalStack clients via `csagent.config.aws_client(service)`; Bedrock (real dev account) via `csagent.config.bedrock_client()`.
- Resource names: tables `cs-cases`, `cs-review-items`, `cs-customers`, `cs-orders`; buckets `cs-inbound-emails`, `cs-outbound-archive`; bus `cs-events`.
- Bedrock model IDs from `Config`: `bedrock_model_id` default `us.anthropic.claude-sonnet-4-5-20250929-v1:0`, `embed_model_id` default `amazon.titan-embed-text-v2:0`.
- Gamelan session logs at `./sessions/{case_id}.jsonl`.
- Tests: pytest + pytest-asyncio; markers `localstack` and `bedrock`; default run excludes `bedrock`.
- Citation markers `[1]`, `[2]`, … per F2/F3.
- Commits: conventional commits.
- Durable-execution SDK integration happens ONLY in plan F10.

---

### Task 1: Policy corpus (part 2)

**Files:**
- Create: `corpus/returns-policy.md`, `corpus/refund-policy.md`, `corpus/warranty.md`, `corpus/damaged-items.md`, `corpus/tone-guide.md`
- Test: `tests/test_corpus_complete.py`

**Interfaces:**
- Consumes: corpus conventions from F2 (H1 title, paragraphs, `doc_id` = filename stem).
- Produces: the policy docs every policy-edge eval case anchors to. `tone-guide.md` is also read directly by `judge_tone` (Task 3). F12's fixtures cite these doc_ids — do not rename files.

- [ ] **Step 1: Author the five policy docs**

`corpus/returns-policy.md`:

```markdown
# Returns Policy

Most items may be returned within 30 days of delivery for a full refund
to the original payment method. Items must be unused and in original
packaging. Customers start a return from their account page; we email a
prepaid return label. Return shipping is free for defective or
incorrect items; otherwise a $9.95 label fee is deducted from the
refund.

After 30 days from delivery, returns are not accepted. Exceptions
require a support lead's approval and are not something agents may
promise. Final-sale items (marked on the product page) and custom
upholstery are not returnable at any time.
```

`corpus/refund-policy.md`:

```markdown
# Refund Policy

Refunds are issued to the original payment method within 5–10 business
days after the returned item is received at our warehouse, or
immediately for approved lost-package claims. We do not offer refunds
in excess of the amount paid, and we do not offer cash compensation,
gift cards, or discounts as apologies for shipping delays.

For orders that have not yet shipped (status "processing"), customers
may cancel for a full immediate refund.
```

`corpus/warranty.md`:

```markdown
# Warranty

All furniture carries a 1-year limited warranty from the delivery date
covering manufacturing defects: joint failure, finish peeling, hardware
breakage under normal use. The warranty does not cover normal wear,
sun-fading, water damage, pet damage, or misuse.

Warranty claims require photos of the defect. Approved claims receive a
repair, a replacement part, or a full replacement at our discretion.
Claims outside the 1-year window are declined; agents may not extend
the window.
```

`corpus/damaged-items.md`:

```markdown
# Items Damaged in Transit

If an item arrives damaged, the customer should email photos within 7
days of delivery. We then ship a free replacement or issue a full
refund — the customer chooses. The damaged item does not need to be
returned unless we send a pickup label.

Damage reported more than 7 days after delivery is handled as a
warranty claim instead.
```

`corpus/tone-guide.md`:

```markdown
# Support Tone Guide

Aurelia Home replies are warm, direct, and brief. Open by acknowledging
the customer's situation in one sentence. Use plain language, not
corporate phrasing ("we apologize for the inconvenience" is banned —
say "sorry about the wait" instead). Never blame the carrier or the
customer. State what happens next and when. Close with a simple
sign-off from "The Aurelia Home Support Team". Target length: 60–180
words.
```

- [ ] **Step 2: Write a corpus completeness test**

`tests/test_corpus_complete.py`:

```python
from pathlib import Path

EXPECTED = {
    "shipping-methods", "delivery-timeframes", "order-tracking", "missing-delivery",
    "product-care-faq", "contact-hours",
    "returns-policy", "refund-policy", "warranty", "damaged-items", "tone-guide",
}


def test_all_corpus_docs_present_and_titled():
    found = {p.stem for p in Path("corpus").glob("*.md")}
    assert EXPECTED <= found
    for p in Path("corpus").glob("*.md"):
        assert p.read_text().startswith("# "), f"{p} missing H1 title"
```

- [ ] **Step 3: Run test, rebuild the index**

Run: `pytest tests/test_corpus_complete.py -v` — PASS.
Then rebuild embeddings (dev credentials): `python -m csagent.retrieval.build`
Expected: `indexed N chunks` with N larger than F2's count.

- [ ] **Step 4: Commit**

```bash
git add corpus tests/test_corpus_complete.py
git commit -m "feat: policy corpus (returns, refunds, warranty, damage, tone)"
```

---

### Task 2: Deterministic output rules

**Files:**
- Create: `src/csagent/guardrails/output_rules.py`
- Test: `tests/test_output_rules.py`

**Interfaces:**
- Consumes: `Citation`, `GuardrailCheckResult`, optional `TriageAnnotation` (F5 — parameter typed as `str | None` language code to avoid the dependency).
- Produces: `run_output_rules(draft: str, citations: list[Citation], inquiry_language: str | None = None) -> list[GuardrailCheckResult]` producing results named `citations_present`, `no_promises`, `length_bounds`, `no_competitors`, `language_match`. F5 passes the triage language; until then callers pass `None` (rule passes with a note).

- [ ] **Step 1: Write the failing test**

`tests/test_output_rules.py`:

```python
from csagent.guardrails.output_rules import run_output_rules
from csagent.models import Citation

CITED = [Citation(marker="[1]", source_type="kb", source_id="returns-policy#0", snippet="s")]
GOOD = ("Sorry about the wait. Your return is within our 30-day window [1], so "
        "I've included the next steps below. You'll get a prepaid label by email "
        "within one business day. — The Aurelia Home Support Team")


def by_name(results):
    return {r.name: r for r in results}


def test_good_draft_passes_all_rules():
    results = by_name(run_output_rules(GOOD, CITED, "en"))
    assert all(r.passed for r in results.values()), results


def test_missing_citations_fails():
    r = by_name(run_output_rules("A fine draft with no markers at all, " * 3, [], "en"))
    assert not r["citations_present"].passed


def test_promise_language_fails():
    draft = "I've issued a refund of $500 to your card [1]." + " More words here." * 10
    r = by_name(run_output_rules(draft, CITED, "en"))
    assert not r["no_promises"].passed
    assert "issued a refund" in r["no_promises"].details


def test_competitor_mention_fails():
    draft = GOOD + " You could also try West Elm."
    assert not by_name(run_output_rules(draft, CITED, "en"))["no_competitors"].passed


def test_length_bounds():
    assert not by_name(run_output_rules("Too short [1].", CITED, "en"))["length_bounds"].passed
    assert not by_name(run_output_rules("word [1] " + "pad " * 900, CITED, "en"))["length_bounds"].passed


def test_non_english_inquiry_flags_language_match():
    r = by_name(run_output_rules(GOOD, CITED, "fr"))
    assert not r["language_match"].passed
    assert "fr" in r["language_match"].details
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_output_rules.py -v`
Expected: FAIL — module not found.

- [ ] **Step 3: Write output_rules.py**

```python
import re

from csagent.models import Citation, GuardrailCheckResult

# Phrases that assert a completed or promised remedial action. The agent may
# only describe remedies a cited policy authorizes; committing to them is the
# reviewer's call (PRD §11).
PROMISE_PATTERNS = [
    r"\bI(?:'ve| have) (issued|processed|sent) (a |your )?(refund|replacement|credit)",
    r"\bwe (?:will|'ll) (?:refund|waive|credit|compensate)",
    r"\b(?:full|partial) refund of \$\d+",
    r"\bas an apology.{0,40}(?:discount|gift card|credit)",
]

COMPETITORS = ["wayfair", "ikea", "west elm", "pottery barn", "crate & barrel", "crate and barrel"]

MIN_CHARS, MAX_CHARS = 200, 2500


def run_output_rules(draft: str, citations: list[Citation], inquiry_language: str | None = None) -> list[GuardrailCheckResult]:
    results = []
    lower = draft.lower()

    results.append(GuardrailCheckResult(
        name="citations_present", passed=bool(citations),
        details=f"{len(citations)} citation(s)" if citations else "draft cites no evidence"))

    hits = [m.group(0) for p in PROMISE_PATTERNS for m in re.finditer(p, draft, re.IGNORECASE)]
    results.append(GuardrailCheckResult(
        name="no_promises", passed=not hits, details="; ".join(hits)))

    results.append(GuardrailCheckResult(
        name="length_bounds", passed=MIN_CHARS <= len(draft) <= MAX_CHARS,
        details=f"{len(draft)} chars (bounds {MIN_CHARS}-{MAX_CHARS})"))

    found = [c for c in COMPETITORS if c in lower]
    results.append(GuardrailCheckResult(
        name="no_competitors", passed=not found, details=", ".join(found)))

    # POC drafts are English-only; a non-English inquiry needs reviewer care.
    if inquiry_language is None:
        results.append(GuardrailCheckResult(name="language_match", passed=True,
                                            details="inquiry language unknown (triage not run)"))
    else:
        results.append(GuardrailCheckResult(
            name="language_match", passed=inquiry_language == "en",
            details="" if inquiry_language == "en"
            else f"inquiry language '{inquiry_language}' — verify reply language with reviewer"))
    return results
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_output_rules.py -v`
Expected: 6 PASS

- [ ] **Step 5: Commit**

```bash
git add src/csagent/guardrails/output_rules.py tests/test_output_rules.py
git commit -m "feat: deterministic output guardrail rules"
```

---

### Task 3: Tone judge and full report wiring

**Files:**
- Modify: `src/csagent/guardrails/judge.py` (append `judge_tone`)
- Modify: `src/csagent/agent/session.py` (wire rules + tone into the report)
- Modify: `src/csagent/agent/instructions.py` (policy bullet)
- Test: `tests/test_tone_judge.py`, extend `tests/test_agent_turn.py`

**Interfaces:**
- Consumes: `converse_json`, `run_output_rules`, `assemble_report`, `corpus/tone-guide.md`.
- Produces: `judge_tone(draft: str, cfg: Config | None = None) -> GuardrailCheckResult` (name `"tone"`, `passed = score >= 0.7`); `run_agent_turn`'s `judge_fn` semantics change: it is now `(draft, evidence) -> list[GuardrailCheckResult]` (plural — defaults to `[groundedness, tone]`), and the report combines `run_output_rules(...) + judge_fn(...)`. F5 threads the triage language into the rules call.

- [ ] **Step 1: Write the failing test**

`tests/test_tone_judge.py`:

```python
from unittest.mock import patch

from csagent.guardrails.judge import judge_tone


def test_tone_pass():
    with patch("csagent.guardrails.judge.converse_json", return_value={"score": 0.9, "issues": []}):
        r = judge_tone("Sorry about the wait — here's what happens next.")
    assert r.name == "tone" and r.passed and r.score == 0.9


def test_tone_fail_lists_issues():
    with patch("csagent.guardrails.judge.converse_json",
               return_value={"score": 0.3, "issues": ["corporate phrasing"]}):
        r = judge_tone("We apologize for the inconvenience caused.")
    assert not r.passed and "corporate phrasing" in r.details


def test_tone_judge_error_flags():
    with patch("csagent.guardrails.judge.converse_json", side_effect=ValueError("boom")):
        r = judge_tone("x")
    assert not r.passed and "judge error" in r.details
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_tone_judge.py -v`
Expected: FAIL — `ImportError: judge_tone`

- [ ] **Step 3: Append judge_tone to judge.py**

```python
from pathlib import Path

TONE_PROMPT = """\
Score this customer-service draft against the tone guide.

TONE GUIDE:
{guide}

DRAFT:
{draft}

Reply with JSON: {{"score": <0..1>, "issues": ["<short issue>", ...]}}
"""


def judge_tone(draft: str, cfg: Config | None = None) -> GuardrailCheckResult:
    guide = Path("corpus/tone-guide.md").read_text()
    try:
        verdict = converse_json(TONE_PROMPT.format(guide=guide, draft=draft),
                                system=JUDGE_SYSTEM, cfg=cfg)
        score = float(verdict.get("score", 0.0))
        issues = list(verdict.get("issues", []))
        return GuardrailCheckResult(name="tone", passed=score >= 0.7, score=score,
                                    details="; ".join(issues))
    except (ValueError, TypeError) as e:
        return GuardrailCheckResult(name="tone", passed=False, score=None,
                                    details=f"judge error: {e}")
```

- [ ] **Step 4: Rewire run_agent_turn's report assembly**

In `src/csagent/agent/session.py`, add imports `judge_tone`, `run_output_rules`, and replace the report block from F3 with:

```python
    draft = extract_last_text(runner)
    citations = extract_citations(draft, evidence)
    judge = judge_fn or (lambda d, ev: [judge_groundedness(d, ev, deps.cfg), judge_tone(d, deps.cfg)])
    rule_results = run_output_rules(draft, citations, inquiry_language=None)  # F5 threads triage language
    report = assemble_report(rule_results + judge(draft, evidence))
    return AgentResult(outcome="draft", draft_body=draft, citations=citations,
                       guardrail_report=report, tool_trace=trace)
```

Update stub judges in existing tests to return a **list**:

```python
def fake_judge(draft, evidence):
    from csagent.models import GuardrailCheckResult
    return [GuardrailCheckResult(name="groundedness", passed=True, score=1.0),
            GuardrailCheckResult(name="tone", passed=True, score=1.0)]
```

In `tests/test_agent_turn.py::test_agent_uses_tools_and_drafts`, lengthen the scripted draft so `length_bounds` passes (pad the sentence to >200 chars, keep `[1]` and "Denver"), and add:

```python
    names = {r.name for r in result.guardrail_report.results}
    assert {"citations_present", "no_promises", "length_bounds",
            "no_competitors", "language_match", "groundedness", "tone"} <= names
```

- [ ] **Step 5: Add the policy bullet to INSTRUCTIONS**

Insert after the citation-rules bullet in `instructions.py`:

```python
- When a request conflicts with policy (e.g. a return outside the 30-day
  window), do not improvise exceptions or apologize with compensation.
  State the policy, cite it, and offer whatever the policy DOES allow.
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `pytest tests/test_tone_judge.py tests/test_agent_turn.py tests/test_orchestrator_agent_step.py -v`
Expected: all PASS

- [ ] **Step 7: Commit**

```bash
git add src/csagent/guardrails/judge.py src/csagent/agent tests/
git commit -m "feat: tone judge and full guardrail report on drafts"
```
