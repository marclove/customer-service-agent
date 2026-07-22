"""Core data model for csagent (PRD "Data Model" section): every pydantic
BaseModel that flows between the workflow, the agent session, guardrails, the
review UI, and the stores package. This module owns the shapes only — no
persistence or business logic lives here (see ``stores`` for DynamoDB
mapping)."""

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field

CaseStatus = Literal["processing", "pending_review", "redrafting", "closed", "manual"]


def now_iso() -> str:
    """Current UTC time as an ISO-8601 string — the timestamp format used
    uniformly across every model's ``created_at``/``updated_at``-style fields."""
    return datetime.now(timezone.utc).isoformat()


class ParsedEmail(BaseModel):
    """A raw inbound email after MIME parsing, before a Case exists (F1). The
    plain-fields output of ``ingress.parser.parse_email``, consumed by the
    workflow's ingest step to construct the Case."""

    message_id: str
    from_addr: str
    subject: str
    body: str


class Case(BaseModel):
    """The unit of work for one inbound customer email, tracked end-to-end
    from ingest through send/close. ``status`` is the lifecycle state machine
    driven by the workflow (processing -> pending_review/manual ->
    redrafting -> closed/manual); ``turn_count`` caps agent redraft attempts
    (F8). Persisted via ``stores.dynamo.CaseStore`` and re-read by the review
    UI and durable workflow resume path."""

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
    """Output of the triage guardrail (F5): classifies an inbound email
    before any draft is attempted, so spam/abuse/off-topic/injection mail is
    routed to manual review instead of being drafted against. Carried on
    ``AgentResult.triage`` for visibility even when the case proceeds to a
    draft."""

    category: TriageCategory
    confidence: float
    language: str = "en"          # ISO 639-1
    flags: list[str] = Field(default_factory=list)


class Customer(BaseModel):
    """A known Aurelia Home customer, keyed by email; seeded from fixtures and
    looked up by the agent's order-lookup tool to scope which orders a
    customer may ask about."""

    email: str
    name: str
    created_at: str = Field(default_factory=now_iso)


class TrackingEvent(BaseModel):
    """One entry in an Order's shipment history, e.g. a carrier scan — the
    granular data the agent cites when answering "where is my package"."""

    timestamp: str
    status: str
    location: str = ""


class Order(BaseModel):
    """A customer's purchase, with the shipment history the agent draws on to
    answer order-status questions and ground its replies with tool citations
    (F3). Seeded from fixtures and read (never written) by the agent's
    order-lookup tool."""

    order_id: str
    customer_email: str
    status: OrderStatus
    items: list[str]
    order_date: str
    carrier: str | None = None
    tracking_events: list[TrackingEvent] = Field(default_factory=list)


class Citation(BaseModel):
    """One traceable source backing a claim in a drafted reply (F3): either a
    KB passage or a tool-call result. ``marker`` is the inline reference
    (e.g. "[1]") the draft body points back to; ``source_id`` is the KB
    chunk id for a "kb" citation, or a synthesized ``"{tool_name}:{key}"``
    string for a "tool" citation (e.g. "lookup_order:{order_id}",
    "lookup_customer:{email}") identifying which tool result it came from."""

    marker: str                       # e.g. "[1]"
    source_type: Literal["kb", "tool"]
    source_id: str                    # chunk_id, or "{tool_name}:{key}"
    snippet: str


class TokenUsage(BaseModel):
    """Raw LLM token counts for one component of a turn (no cost math —
    consumers do their own pricing). Attached per component ("agent",
    "judge", "triage") on ``AgentResult.usage`` / ``ReviewItem.usage``."""

    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens


class GuardrailCheckResult(BaseModel):
    """The pass/fail (plus optional score) outcome of a single guardrail
    check (e.g. one output rule, or the LLM judge) run against a draft."""

    name: str
    passed: bool
    score: float | None = None
    details: str = ""


class GuardrailReport(BaseModel):
    """The full layered guardrail verdict for one agent turn: every
    individual check result plus a rolled-up ``needs_attention`` flag (true
    if any check failed) that the review UI surfaces to the human reviewer."""

    results: list[GuardrailCheckResult] = Field(default_factory=list)
    needs_attention: bool = False


class AgentResult(BaseModel):
    """What one gamelan agent turn hands back to the workflow: either a
    drafted reply (with its citations, guardrail report, and tool-call trace)
    or an escalation to manual review with no draft attempted (F5). This is
    the boundary object between the ``agent`` package and the workflow —
    the workflow never inspects gamelan internals directly."""

    outcome: Literal["draft", "escalate"]
    draft_body: str | None = None
    citations: list[Citation] = Field(default_factory=list)
    guardrail_report: GuardrailReport = Field(default_factory=GuardrailReport)
    tool_trace: list[dict] = Field(default_factory=list)
    triage: TriageAnnotation | None = None
    usage: dict[str, TokenUsage] = Field(default_factory=dict)


ReviewDecision = Literal["approve", "edit", "reject"]


class ReviewItem(BaseModel):
    """The human-facing queue entry for one case's pending draft (F7): what
    the reviewer sees (draft, citations, guardrail report, tool trace, risk
    flags) and what they record (decision, any edited body, notes driving a
    redraft on reject (F8)). ``callback_token`` is the opaque id the durable
    workflow's ``wait_for_callback`` step matches against the review UI's
    decision POST — the review UI request must present the same token
    it rendered, or the decision is treated as stale (see
    ``review_ui.app``). ``edit_distance`` is filled in at send time
    (``workflow.step_send``) as the normalized distance between the original
    draft and the body actually sent — zero for a plain approve, nonzero for
    an edit."""

    case_id: str
    draft_body: str
    citations: list[Citation] = Field(default_factory=list)
    guardrail_report: GuardrailReport = Field(default_factory=GuardrailReport)
    tool_trace: list[dict] = Field(default_factory=list)
    triage: TriageAnnotation | None = None
    usage: dict[str, TokenUsage] = Field(default_factory=dict)
    flags: list[str] = Field(default_factory=list)
    callback_token: str
    status: Literal["pending_review", "decided"] = "pending_review"
    decision: ReviewDecision | None = None
    edited_body: str | None = None
    reviewer_notes: str | None = None
    created_at: str = Field(default_factory=now_iso)
    decided_at: str | None = None
    edit_distance: float | None = None
