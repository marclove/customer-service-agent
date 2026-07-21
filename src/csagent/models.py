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
    outbound_ref: str | None = None
    # Set when the case is handled by the durable workflow (F10/I1): the SDK
    # execution ARN and the on-disk store dir the review UI rebuilds an executor
    # against to resolve the human-review wait_for_callback. Both stay None on
    # the non-durable orchestrator path (eval harness / interactive demo).
    durable_arn: str | None = None
    durable_store_dir: str | None = None


OrderStatus = Literal[
    "processing", "shipped", "delayed", "delivered",
    "return_window_expired", "return_in_progress", "refunded",
]

TriageCategory = Literal["legit", "spam", "abuse", "injection", "off_topic"]


class TriageAnnotation(BaseModel):
    category: TriageCategory
    confidence: float
    language: str = "en"          # ISO 639-1
    flags: list[str] = Field(default_factory=list)


class Customer(BaseModel):
    email: str
    name: str
    created_at: str = Field(default_factory=now_iso)


class TrackingEvent(BaseModel):
    timestamp: str
    status: str
    location: str = ""


class Order(BaseModel):
    order_id: str
    customer_email: str
    status: OrderStatus
    items: list[str]
    order_date: str
    carrier: str | None = None
    tracking_events: list[TrackingEvent] = Field(default_factory=list)


class Citation(BaseModel):
    marker: str                       # e.g. "[1]"
    source_type: Literal["kb", "tool"]
    source_id: str                    # chunk_id or "{tool}:{call_index}"
    snippet: str


class GuardrailCheckResult(BaseModel):
    name: str
    passed: bool
    score: float | None = None
    details: str = ""


class GuardrailReport(BaseModel):
    results: list[GuardrailCheckResult] = Field(default_factory=list)
    needs_attention: bool = False


class AgentResult(BaseModel):
    outcome: Literal["draft", "escalate"]
    draft_body: str | None = None
    citations: list[Citation] = Field(default_factory=list)
    guardrail_report: GuardrailReport = Field(default_factory=GuardrailReport)
    tool_trace: list[dict] = Field(default_factory=list)
    triage: TriageAnnotation | None = None


ReviewDecision = Literal["approve", "edit", "reject"]


class ReviewItem(BaseModel):
    case_id: str
    draft_body: str
    citations: list[Citation] = Field(default_factory=list)
    guardrail_report: GuardrailReport = Field(default_factory=GuardrailReport)
    tool_trace: list[dict] = Field(default_factory=list)
    flags: list[str] = Field(default_factory=list)
    callback_token: str
    status: Literal["pending_review", "decided"] = "pending_review"
    decision: ReviewDecision | None = None
    edited_body: str | None = None
    reviewer_notes: str | None = None
    created_at: str = Field(default_factory=now_iso)
    decided_at: str | None = None
    edit_distance: float | None = None
