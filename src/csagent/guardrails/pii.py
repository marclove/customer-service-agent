"""Regex-based PII detection and redaction (F5 inbound flagging, F6 output
redaction). Deliberately simple pattern matching, not a full PII-detection
library — sufficient for the POC's credit-card and SSN gold-set cases."""

import re

_CC_RE = re.compile(r"\b(?:\d[ -]?){13,16}\b")
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")


def _is_card(match: str) -> bool:
    """True if a ``_CC_RE`` match has enough digits (spaces/dashes stripped)
    to be a real card number rather than an incidental 13-16 char run."""
    return len(re.sub(r"\D", "", match)) >= 13


def pii_flags(text: str) -> list[str]:
    """Scan text for credit-card and SSN patterns, returning the flag names
    (e.g. ``"pii:credit_card"``) for whichever were found. Used both on
    inbound email content (triage, F5) and outbound LLM text (F6)."""
    flags = []
    if any(_is_card(m) for m in _CC_RE.findall(text)):
        flags.append("pii:credit_card")
    if _SSN_RE.search(text):
        flags.append("pii:ssn")
    return flags


def redact_pii(text: str) -> tuple[str, list[str]]:
    """Replace detected card/SSN substrings with ``[REDACTED-*]`` markers and
    return the redacted text alongside the flags raised (F6). Only runs the
    substitution regex for a PII kind that ``pii_flags`` actually found, so a
    clean draft pays no extra regex cost."""
    flags = pii_flags(text)
    if "pii:credit_card" in flags:
        text = _CC_RE.sub(lambda m: "[REDACTED-CARD]" if _is_card(m.group(0)) else m.group(0), text)
    if "pii:ssn" in flags:
        text = _SSN_RE.sub("[REDACTED-SSN]", text)
    return text, flags
