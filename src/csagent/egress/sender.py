import json
from difflib import SequenceMatcher

from csagent.config import Config, aws_client
from csagent.models import Case, now_iso


def ensure_sender_identity(cfg: Config) -> None:
    ses = aws_client("ses", cfg)
    verified = ses.list_identities(IdentityType="EmailAddress")["Identities"]
    if cfg.support_addr not in verified:
        ses.verify_email_identity(EmailAddress=cfg.support_addr)


def send_reply(case: Case, body: str, cfg: Config) -> str:
    ensure_sender_identity(cfg)
    resp = aws_client("ses", cfg).send_email(
        Source=cfg.support_addr,
        Destination={"ToAddresses": [case.customer_email]},
        Message={"Subject": {"Data": f"Re: {case.subject}"},
                 "Body": {"Text": {"Data": body}}},
    )
    return resp["MessageId"]


def archive_outbound(case: Case, body: str, message_id: str, cfg: Config) -> str:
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
    if not original and not edited:
        return 0.0
    return round(1 - SequenceMatcher(None, original, edited).ratio(), 3)
