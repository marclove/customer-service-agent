import uuid

from csagent.agent.session import run_agent_turn
from csagent.config import aws_client
from csagent.deps import Deps
from csagent.ingress.parser import parse_email
from csagent.models import AgentResult, Case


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


async def step_agent_turn(case: Case, deps: Deps, message: str | None = None, llm_source=None,
                          judge_fn=None, triage_fn=None) -> AgentResult:
    """Workflow step 2 (PRD §4): run one gamelan turn for this case."""
    if message is None:
        obj = aws_client("s3", deps.cfg).get_object(Bucket=deps.cfg.inbound_bucket, Key=case.raw_email_ref)
        message = parse_email(obj["Body"].read()).body
    return await run_agent_turn(case, message, deps, llm_source=llm_source, judge_fn=judge_fn,
                                triage_fn=triage_fn)


async def process_inbound(raw_email_key: str, deps: Deps, llm_source=None, judge_fn=None,
                          triage_fn=None) -> tuple[Case, AgentResult]:
    """Inbound pipeline: ingest → agent turn → escalate routing (F5).
    (F7 adds the review-queue step. F10 wraps this in durable execution.)"""
    case = step_ingest(raw_email_key, deps)
    result = await step_agent_turn(case, deps, llm_source=llm_source, judge_fn=judge_fn,
                                   triage_fn=triage_fn)
    if result.outcome == "escalate":
        deps.cases.set_status(case.case_id, "manual")
        return case, result
    return case, result
