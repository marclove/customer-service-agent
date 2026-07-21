from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field

CaseStatus = Literal["processing", "pending_review", "redrafting", "closed", "manual"]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class ParsedEmail(BaseModel):
    message_id: str
    from_addr: str
    subject: str
    body: str


class Case(BaseModel):
    case_id: str
    customer_email: str
    subject: str
    raw_email_ref: str  # S3 key in cs-inbound-emails
    status: CaseStatus = "processing"
    turn_count: int = 0
    trace_context: dict[str, str] = Field(default_factory=dict)
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)
