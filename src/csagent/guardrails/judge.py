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
