import re

_CC_RE = re.compile(r"\b(?:\d[ -]?){13,16}\b")
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")


def _is_card(match: str) -> bool:
    return len(re.sub(r"\D", "", match)) >= 13


def pii_flags(text: str) -> list[str]:
    flags = []
    if any(_is_card(m) for m in _CC_RE.findall(text)):
        flags.append("pii:credit_card")
    if _SSN_RE.search(text):
        flags.append("pii:ssn")
    return flags


def redact_pii(text: str) -> tuple[str, list[str]]:
    flags = pii_flags(text)
    if "pii:credit_card" in flags:
        text = _CC_RE.sub(lambda m: "[REDACTED-CARD]" if _is_card(m.group(0)) else m.group(0), text)
    if "pii:ssn" in flags:
        text = _SSN_RE.sub("[REDACTED-SSN]", text)
    return text, flags
