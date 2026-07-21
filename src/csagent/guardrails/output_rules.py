"""Deterministic output-rule layer of the draft guardrail (F3, F4; PRD §11):
regex/length/vocabulary checks run against the finished draft before the LLM
judge. These are cheap, non-LLM checks — no network call, fully
reproducible — so they run on every draft regardless of judge availability."""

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
    """Run every deterministic output rule against a finished draft and
    return one ``GuardrailCheckResult`` per rule (F3, F4): citations present,
    no unauthorized remedy promises, length within bounds, no competitor
    mentions, and reply language matching the inquiry (English-only replies
    for this POC, so any non-English inquiry fails ``language_match`` and
    relies on reviewer judgment). ``inquiry_language`` is ``None`` when triage
    didn't run (e.g. a redraft turn), in which case that check passes
    automatically rather than penalizing a draft for missing information."""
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
