import json
import sys
import uuid
from pathlib import Path

from csagent.config import Config, aws_client
from csagent.ingress.parser import parse_email


def send_email_fixture(path: str | Path, cfg: Config | None = None) -> str:
    """Simulate the SES inbound receipt rule. Writes the raw message to S3 (the
    content path) and publishes a lightweight EventBridge notification carrying
    only metadata — the S3 location plus the SES message ID (the control path).
    The message ID lets the ingestion point dedup without fetching the content."""
    cfg = cfg or Config()
    raw = Path(path).read_bytes()
    key = f"inbound/{uuid.uuid4().hex}.eml"
    aws_client("s3", cfg).put_object(Bucket=cfg.inbound_bucket, Key=key, Body=raw)
    message_id = parse_email(raw).message_id or f"<{uuid.uuid4().hex}@ingress.local>"
    aws_client("events", cfg).put_events(
        Entries=[
            {
                "EventBusName": cfg.event_bus,
                "Source": "csagent.ingress",
                "DetailType": "EmailReceived",
                "Detail": json.dumps(
                    {"bucket": cfg.inbound_bucket, "key": key, "message_id": message_id}
                ),
            }
        ]
    )
    return key


if __name__ == "__main__":
    print(send_email_fixture(sys.argv[1]))
