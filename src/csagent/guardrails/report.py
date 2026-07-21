"""Combines guardrail check results from every layer (output rules, LLM
judge, tool firewall, PII redaction) into the single ``GuardrailReport`` a
``ReviewItem`` carries into the queue (F7)."""

from csagent.models import GuardrailCheckResult, GuardrailReport


def assemble_report(results: list[GuardrailCheckResult]) -> GuardrailReport:
    """Fold every check result (deterministic rules + judge + tool/PII
    defense checks) into one ``GuardrailReport``; ``needs_attention`` is set
    if any single check failed. Failures never block queueing — they only
    flag the draft for closer reviewer attention (PRD §11)."""
    return GuardrailReport(results=results, needs_attention=any(not r.passed for r in results))
