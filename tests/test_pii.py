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
