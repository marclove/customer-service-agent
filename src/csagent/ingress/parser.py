import email
import email.policy

from csagent.models import ParsedEmail


def parse_email(raw: bytes) -> ParsedEmail:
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
