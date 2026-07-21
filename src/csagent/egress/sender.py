"""Egress (F9): sends the reviewer-approved reply via simulated SES and
archives the outbound message to S3, plus a small helper scoring how much a
reviewer edited the draft before approving it. Invoked from
``workflow/orchestrator.py``'s send step, never directly by the agent."""

import json
from difflib import SequenceMatcher

from csagent.config import Config, aws_client
from csagent.models import Case, now_iso


def ensure_sender_identity(cfg: Config) -> None:
    """Verify ``cfg.support_addr`` as a SES sender identity if it isn't
    already, so ``send_email`` doesn't fail against LocalStack/sandboxed SES.
    Called before every send since identity verification isn't assumed to
    persist across runs."""
    ses = aws_client("ses", cfg)
    verified = ses.list_identities(IdentityType="EmailAddress")["Identities"]
    if cfg.support_addr not in verified:
        ses.verify_email_identity(EmailAddress=cfg.support_addr)


def send_reply(case: Case, body: str, cfg: Config) -> str:
    """(F9) Send the approved reply to the customer via SES, subject
    threaded as ``Re: <original subject>``. Returns the SES message id, which
    is recorded alongside the archived copy for audit purposes."""
    ensure_sender_identity(cfg)
    resp = aws_client("ses", cfg).send_email(
        Source=cfg.support_addr,
        Destination={"ToAddresses": [case.customer_email]},
        Message={"Subject": {"Data": f"Re: {case.subject}"},
                 "Body": {"Text": {"Data": body}}},
    )
    return resp["MessageId"]


def archive_outbound(case: Case, body: str, message_id: str, cfg: Config) -> str:
    """(F9) Write a JSON record of the sent reply to
    ``outbound/<case_id>/<timestamp>.json`` in the outbound archive bucket,
    giving every send an audit trail independent of SES. Returns the S3 key."""
    sent_at = now_iso()
    key = f"outbound/{case.case_id}/{sent_at}.json"
    aws_client("s3", cfg).put_object(
        Bucket=cfg.outbound_bucket, Key=key,
        Body=json.dumps({"case_id": case.case_id, "to": case.customer_email,
                         "subject": f"Re: {case.subject}", "body": body,
                         "ses_message_id": message_id, "sent_at": sent_at}),
    )
    return key


def edit_distance(original: str, edited: str) -> float:
    """Score how much a reviewer changed the draft before approving it: 0.0
    means identical, approaching 1.0 means completely rewritten. Uses
    ``SequenceMatcher`` ratio (not true Levenshtein edit distance despite the
    name) as a cheap proxy stored on ``ReviewItem.edit_distance`` for
    reporting (F7)."""
    if not original and not edited:
        return 0.0
    return round(1 - SequenceMatcher(None, original, edited).ratio(), 3)
