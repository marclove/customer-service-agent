import uuid

from csagent.config import aws_client
from csagent.deps import Deps
from csagent.ingress.parser import parse_email
from csagent.models import Case


def step_ingest(raw_email_key: str, deps: Deps) -> Case:
    """Workflow step 1 (PRD §4): read raw email from S3, parse, create Case."""
    obj = aws_client("s3", deps.cfg).get_object(Bucket=deps.cfg.inbound_bucket, Key=raw_email_key)
    parsed = parse_email(obj["Body"].read())
    case = Case(
        case_id=f"C-{uuid.uuid4().hex[:8]}",
        customer_email=parsed.from_addr,
        subject=parsed.subject,
        raw_email_ref=raw_email_key,
    )
    deps.cases.put(case)
    return case


async def process_inbound(raw_email_key: str, deps: Deps) -> Case:
    """Inbound pipeline. F1: ingest only. F2 adds the agent turn, F5 escalate
    routing, F7 the review queue step. F10 wraps this in durable execution."""
    case = step_ingest(raw_email_key, deps)
    return case
