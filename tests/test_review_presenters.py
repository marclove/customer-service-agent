from datetime import datetime, timezone

from csagent.models import GuardrailCheckResult, GuardrailReport, ReviewItem
from csagent.review_ui import presenters


def _item(**kw):
    base = dict(case_id="C-1", draft_body="d", callback_token="t")
    base.update(kw)
    return ReviewItem(**base)


def test_risk_level_low_when_clean():
    assert presenters.risk_level(_item()) == "low"


def test_risk_level_medium_on_needs_attention_only():
    item = _item(guardrail_report=GuardrailReport(
        results=[GuardrailCheckResult(name="g", passed=False)], needs_attention=True))
    assert presenters.risk_level(item) == "medium"


def test_risk_level_high_on_attention_plus_flag():
    item = _item(flags=["pii:credit_card"], guardrail_report=GuardrailReport(
        results=[GuardrailCheckResult(name="g", passed=False)], needs_attention=True))
    assert presenters.risk_level(item) == "high"


def test_guardrail_summary_counts_failures():
    item = _item(guardrail_report=GuardrailReport(results=[
        GuardrailCheckResult(name="a", passed=True),
        GuardrailCheckResult(name="b", passed=False)]))
    assert presenters.guardrail_summary(item) == "1 failed"


def test_guardrail_summary_all_pass():
    item = _item(guardrail_report=GuardrailReport(
        results=[GuardrailCheckResult(name="a", passed=True)]))
    assert presenters.guardrail_summary(item) == "all pass"


def test_guardrail_summary_empty():
    assert presenters.guardrail_summary(_item()) == "—"


def test_format_edit_distance():
    assert presenters.format_edit_distance(0.234) == "23%"
    assert presenters.format_edit_distance(None) == "—"


def test_format_tool_args():
    assert presenters.format_tool_args({"order_id": "O-1001"}) == "order_id=O-1001"
    assert presenters.format_tool_args({}) == "—"


def test_format_relative_time():
    now = datetime(2026, 7, 21, 12, 0, tzinfo=timezone.utc)
    assert presenters.format_relative_time("2026-07-21T11:58:00+00:00", now=now) == "2m ago"
