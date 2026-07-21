import json
import sys
import uuid
from pathlib import Path

from csagent.config import Config, aws_client


def send_email_fixture(path: str | Path, cfg: Config | None = None) -> str:
    cfg = cfg or Config()
    raw = Path(path).read_bytes()
    key = f"inbound/{uuid.uuid4().hex}.eml"
    aws_client("s3", cfg).put_object(Bucket=cfg.inbound_bucket, Key=key, Body=raw)
    aws_client("events", cfg).put_events(
        Entries=[
            {
                "EventBusName": cfg.event_bus,
                "Source": "csagent.ingress",
                "DetailType": "EmailReceived",
                "Detail": json.dumps({"bucket": cfg.inbound_bucket, "key": key}),
            }
        ]
    )
    return key


if __name__ == "__main__":
    print(send_email_fixture(sys.argv[1]))
