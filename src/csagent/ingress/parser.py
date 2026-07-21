"""Raw email parsing for ingest (F1): turns an RFC 5322 byte stream into the
plain fields the rest of the pipeline needs (``ParsedEmail``)."""

import email
import email.policy

from csagent.models import ParsedEmail


def parse_email(raw: bytes) -> ParsedEmail:
    """Parse a raw RFC 5322 message into a ``ParsedEmail`` (F1). Uses the
    modern ``email.policy.default`` API so headers are unfolded and
    whitespace-normalized; prefers the ``text/plain`` body part and falls
    back to an empty body if the message has none (e.g. a malformed or
    non-multipart message with no plain part)."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    body_part = msg.get_body(preferencelist=("plain",))
    body = body_part.get_content() if body_part is not None else ""
    from_addr = email.utils.parseaddr(msg.get("From", ""))[1]
    return ParsedEmail(
        message_id=msg.get("Message-ID", "").strip(),
        from_addr=from_addr,
        subject=msg.get("Subject", "").strip(),
        body=body,
    )
