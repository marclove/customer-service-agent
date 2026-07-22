"""LLM-as-judge layer of the draft guardrail (F3, F12; PRD §11): two
independent one-shot LLM calls (via ``csagent.llm.converse_json``, not the
gamelan agent session) that score a finished draft for groundedness and
tone. Runs after the deterministic ``output_rules`` checks and feeds into the
same guardrail report."""

from pathlib import Path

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
    """F3: ask the judge LLM to check every factual claim in the draft
    against the gathered citations (evidence), and pass only if the reported
    score clears 0.8 AND no claim is listed as unsupported — either alone can
    fail the check. On a malformed judge reply, returns a failed result with
    ``score=None`` and the error in ``details`` rather than raising, so a
    judge outage flags the draft for review instead of crashing the turn."""
    ev_text = "\n".join(f"{c.marker} ({c.source_id}) {c.snippet}" for c in evidence) or "(no evidence gathered)"
    try:
        verdict = converse_json(JUDGE_PROMPT.format(evidence=ev_text, draft=draft),
                                system=JUDGE_SYSTEM, cfg=cfg, component="judge")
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


TONE_PROMPT = """\
Score this customer-service draft against the tone guide.

TONE GUIDE:
{guide}

DRAFT:
{draft}

Reply with JSON: {{"score": <0..1>, "issues": ["<short issue>", ...]}}
"""


def judge_tone(draft: str, cfg: Config | None = None) -> GuardrailCheckResult:
    """Ask the judge LLM to score the draft against the KB tone guide
    (``corpus/tone-guide.md``, read fresh on every call — no caching) and
    pass at score >= 0.7. Same fail-closed-to-failed-check behavior as
    ``judge_groundedness`` on a malformed reply: never raises, always
    surfaces a flagged result."""
    guide = Path("corpus/tone-guide.md").read_text()
    try:
        verdict = converse_json(TONE_PROMPT.format(guide=guide, draft=draft),
                                system=JUDGE_SYSTEM, cfg=cfg, component="judge")
        score = float(verdict.get("score", 0.0))
        issues = list(verdict.get("issues", []))
        return GuardrailCheckResult(name="tone", passed=score >= 0.7, score=score,
                                    details="; ".join(issues))
    except (ValueError, TypeError) as e:
        return GuardrailCheckResult(name="tone", passed=False, score=None,
                                    details=f"judge error: {e}")
