from csagent.models import GuardrailCheckResult, GuardrailReport


def assemble_report(results: list[GuardrailCheckResult]) -> GuardrailReport:
    return GuardrailReport(results=results, needs_attention=any(not r.passed for r in results))
