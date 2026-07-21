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
