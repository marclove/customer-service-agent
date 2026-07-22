"""Assembles and drives one gamelan ``AgentSession`` turn per case: wires the
LLM and tool sources into a ``Router``, resumes or creates the persisted
event log, runs a turn via ``run_turn``, and turns the raw turn output into an
``AgentResult`` (draft + citations + guardrail report) for the workflow to
act on. This is the "agent turn" workflow step (PRD §4 step 2: F2-F6),
plus F8/F10 since the same persisted session is what a redraft turn resumes."""

from pathlib import Path

from gamelan import (
    Connection,
    JsonlEventLog,
    OutboundCheckEntry,
    Router,
    SessionConfig,
    SessionRunner,
    run_turn,
    stdlib,
)

from csagent.agent.citations import extract_citations
from csagent.agent.instructions import first_message
from csagent.agent.tools import build_tool_source
from csagent.config import Config
from csagent.deps import Deps
from csagent.guardrails.judge import judge_groundedness, judge_tone
from csagent.guardrails.output_rules import run_output_rules
from csagent.guardrails.pii import redact_pii
from csagent.guardrails.report import assemble_report
from csagent.guardrails.tool_args import ToolArgCheck
from csagent.guardrails.triage import HARD_FAIL, classify_email
from csagent.llm import collect_usage
from csagent.models import AgentResult, Case, Citation, GuardrailCheckResult, TokenUsage, TriageAnnotation
from csagent.observability.tracing import turn_hooks


def session_log_path(cfg: Config, case_id: str) -> Path:
    """Path to this case's gamelan JSONL event log (F10), one file per
    case ID under ``cfg.sessions_dir``."""
    return Path(cfg.sessions_dir) / f"{case_id}.jsonl"


def user_message(text: str) -> dict:
    """Build the user-turn event data ``run_turn`` expects: a ``parts`` list
    in gamelan's message shape, with token counts left at 0 (the provider
    fills in real usage on the response, not the request)."""
    return {"role": "user", "parts": [{"kind": "text", "text": text}], "input_tokens": 0, "output_tokens": 0}


def to_pairs(events) -> list[tuple[str, dict]]:
    """Normalize a turn's RunnerEvents into (tag, data) pairs for the JSONL
    event log.

    gamelan's ``run_turn`` returns ``list[RunnerEvent]`` observation objects
    (``.type`` in {"event", "dispatched", "check_triggered", "turn_complete"}).
    Only ``type == "event"`` entries are the folded events that make up the
    replayable log; each carries ``.event_tag`` / ``.event_data``. Those are
    exactly the ``(tag, data)`` pairs ``SessionRunner.resume`` replays.
    """
    return [
        (e.event_tag, e.event_data)
        for e in events
        if getattr(e, "type", None) == "event"
    ]


def sum_llm_usage(pairs: list[tuple[str, dict]]) -> TokenUsage:
    """Total the turn's LLM token usage from its folded event pairs. Each
    provider dispatch ends in one ``LlmResponse`` event carrying
    ``input_tokens``/``output_tokens`` (user-message events carry zeros, so a
    straight sum over the tag is correct). This reads the same pairs we
    persist to the JSONL log — deliberately NOT a TurnHook: gamelan 0.0.10
    hands ``on_dispatch_end`` only the first event of a list dispatch, which
    for a real provider is ``LlmContent`` without usage."""
    usage = TokenUsage()
    for tag, data in pairs:
        if tag == "LlmResponse":
            usage.input_tokens += int(data.get("input_tokens") or 0)
            usage.output_tokens += int(data.get("output_tokens") or 0)
    return usage


def _build_router(case: Case, deps: Deps, trace: list[dict], evidence: list[Citation], llm_source=None):
    """Return ``(router, tools)``. The tools source is returned so the custom
    dispatch can enrich ``LlmRequest`` with its discovered schemas."""
    llm = llm_source or _default_llm_source(deps)
    tools = build_tool_source(case, deps, trace, evidence)
    router = Router([Connection("llm", llm), Connection("tools", tools)])
    return router, tools


def _default_llm_source(deps: Deps):
    # Lazy import: the litellm provider is only needed for real turns; tests
    # inject an llm_source. Routes to the configured provider via chat_model —
    # 'anthropic/…' (direct API) by default, 'bedrock/…' when configured.
    from gamelan.providers.litellm import LiteLLMSource

    from csagent.config import chat_model

    return LiteLLMSource(model=chat_model(deps.cfg))


def load_or_create_runner(case: Case, router: Router, cfg: Config, outbound_checks=None):
    """Return (runner, log). If a session log exists, REPLAY it so the runner
    resumes with prior-turn state (F8 redraft, F10 crash-recovery).

    ``outbound_checks`` are baked into the kernel topology: a request type only
    surfaces a ``CheckNeeded`` step if the topology marks its connection
    ``has_check``. The same entries are passed to ``run_turn``, whose default
    check callback looks them up by request type and auto-approves anything
    unmatched (verified against gamelan 0.0.10)."""
    path = session_log_path(cfg, case.case_id)
    config = SessionConfig(router.topology(outbound_checks or None))
    if path.exists():
        log = JsonlEventLog.open(path)
        runner = SessionRunner.resume(stdlib(), config, log.load())
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        log = JsonlEventLog.create(path)
        runner = SessionRunner(stdlib(), config)
    return runner, log


def extract_last_text(runner: SessionRunner) -> str:
    """Pull the assistant's draft text out of the last message in the
    runner's folded state, after a turn completes.

    Handles two message shapes because this runs against both the scripted
    LLM double used in tests (gamelan's ``parts: [{"kind":"text",...}]``) and
    a real provider via LiteLLM (an OpenAI/Anthropic-style ``content`` field:
    a string, a single text-block dict, or a list of blocks). Concatenates
    all text found across whichever shape is present."""
    messages = runner.get_state().get("messages") or []
    if not messages:
        return ""
    last = messages[-1]
    if not isinstance(last, dict):
        last = {"parts": getattr(last, "parts", None), "content": getattr(last, "content", None)}
    texts: list[str] = []
    # Scripted-double / gamelan `parts` shape: [{"kind":"text","text":...}].
    for p in last.get("parts") or []:
        if isinstance(p, dict) and p.get("kind") == "text":
            texts.append(p.get("text", ""))
    # Real provider (LiteLLM/OpenAI/Anthropic) `content` shape: a text block
    # dict {"type":"text","text":...}, a list of such blocks, or a plain string.
    content = last.get("content")
    if isinstance(content, dict):
        content = [content]
    elif isinstance(content, str):
        content = [{"type": "text", "text": content}]
    for c in content or []:
        if isinstance(c, dict) and c.get("type") == "text":
            texts.append(c.get("text", ""))
    return "\n".join(t for t in texts if t).strip()


def make_dispatch(router: Router, tools):
    """A ``run_turn`` dispatch callback that replicates the default dispatch
    (route via the router, enrich ``LlmRequest`` with discovered tool schemas)
    AND redacts PII from ``LlmResponse`` text parts on the way back.

    Mirrors ``gamelan.run._make_default_dispatch``: a source's ``dispatch`` may
    be an async generator (``ToolSource``) or a coroutine returning a single
    ``(tag, data)`` tuple (the scripted LLM double), so both shapes are handled
    and a list of result events is returned. Applied redaction flags accumulate
    on ``dispatch.redactions`` for the guardrail report."""

    async def dispatch(request_type: str, request_data: dict) -> list[tuple[str, dict]]:
        """Resolve, dispatch, and redact one request. Always returns a list
        of ``(tag, data)`` result events, whether the underlying source
        streamed several (``ToolSource``) or returned a single tuple (the
        scripted LLM double) — ``run_turn`` folds every entry in the list."""
        conn = router.resolve(request_type)
        if conn is None:
            raise LookupError(f"no source for {request_type}")
        source_data = dict(request_data)
        if request_type == "LlmRequest":
            source_data["tools"] = await tools.discover()

        try:
            stream = conn.source.dispatch(request_type, source_data, None)
        except TypeError:
            stream = conn.source.dispatch(request_type, source_data)
        events = [e async for e in stream] if hasattr(stream, "__aiter__") else [await stream]

        out = []
        for tag, result in events:
            if tag == "LlmResponse":
                parts = []
                for part in result.get("parts", []):
                    if part.get("kind") == "text":
                        redacted, flags = redact_pii(part["text"])
                        part = {**part, "text": redacted}
                        if flags:
                            dispatch.redactions.extend(flags)
                    parts.append(part)
                result = {**result, "parts": parts}
            elif tag == "LlmContent":
                # Real provider carries assistant text in a content block, not
                # in LlmResponse.parts — redact it here too so the PII guardrail
                # is effective against the live LLM. Cover every shape
                # extract_last_text reads (text-block dict, list of blocks, or
                # bare string) so redaction never lags behind extraction.
                content = result.get("content")
                if isinstance(content, str):
                    redacted, flags = redact_pii(content)
                    if flags:
                        dispatch.redactions.extend(flags)
                    result = {**result, "content": redacted}
                elif isinstance(content, (dict, list)):
                    blocks = [content] if isinstance(content, dict) else content
                    redacted_blocks = []
                    for block in blocks:
                        if isinstance(block, dict) and block.get("type") == "text":
                            redacted, flags = redact_pii(block.get("text", ""))
                            if flags:
                                dispatch.redactions.extend(flags)
                            block = {**block, "text": redacted}
                        redacted_blocks.append(block)
                    result = {
                        **result,
                        "content": redacted_blocks[0] if isinstance(content, dict) else redacted_blocks,
                    }
            out.append((tag, result))

        # gamelan 0.0.10 workaround: run_turn hands TurnHooks (incl. the OTel
        # hook) only the FIRST event of a list dispatch, but providers put
        # usage on the LAST (LlmResponse). Copy the counts forward so LLM
        # spans get gen_ai.usage.* attributes. Delete when upstream passes
        # hooks the full result list. The extra keys ride into the event log;
        # replay ignores them (see test_enriched_event_log_replays).
        if request_type == "LlmRequest" and len(out) > 1:
            final_tag, final_data = out[-1]
            first_tag, first_data = out[0]
            if final_tag == "LlmResponse":
                out[0] = (first_tag, {**first_data,
                                      "input_tokens": final_data.get("input_tokens", 0),
                                      "output_tokens": final_data.get("output_tokens", 0)})
        return out

    dispatch.redactions = []
    return dispatch


async def run_agent_turn(case: Case, message: str, deps: Deps, llm_source=None, judge_fn=None,
                         triage_fn=None) -> AgentResult:
    """Workflow step 2 (F2): run one agent turn — triage the inbound email on
    turn 1 only (F5), assemble tools/router, resume or create the persisted
    session (F8, F10), drive the turn, then extract the draft, its citations
    (F3), and a full guardrail report (deterministic rules + LLM judge +
    tool-firewall/PII-redaction results, F4, F6) into an ``AgentResult``.

    Hard-fail triage categories (spam/abuse/injection) short-circuit before
    any tools or LLM run: the case escalates to manual review with no draft
    attempted. ``llm_source``/``judge_fn``/``triage_fn`` let tests substitute
    scripted doubles for the real LLM, judge, and triage classifier.

    The entire turn runs inside ``collect_usage()`` so per-component token
    usage (agent/judge/triage) lands on the returned ``AgentResult.usage``."""
    with collect_usage() as collected:
        triage: TriageAnnotation | None = None
        if case.turn_count == 0:
            do_triage = triage_fn or (lambda s, b: classify_email(s, b, deps.cfg))
            triage = do_triage(case.subject, message)
            if triage.category in HARD_FAIL:
                return AgentResult(outcome="escalate", triage=triage, usage=dict(collected))

        trace: list[dict] = []
        evidence: list[Citation] = []
        router, tools = _build_router(case, deps, trace, evidence, llm_source)

        tool_check = ToolArgCheck()
        outbound_checks = [OutboundCheckEntry(request_type="ToolRequest", source_id="tools",
                                              check=tool_check)]
        runner, log = load_or_create_runner(case, router, deps.cfg, outbound_checks)

        text = first_message(case, message, triage) if case.turn_count == 0 else message
        dispatch = make_dispatch(router, tools)
        events = await run_turn(runner, router, outbound_checks, "LlmResponse", user_message(text),
                                dispatch=dispatch, hooks=turn_hooks())
        pairs = to_pairs(events)
        for pair in pairs:
            log.append(pair)

        deps.cases.increment_turn(case.case_id)
        draft = extract_last_text(runner)
        citations = extract_citations(draft, evidence)
        judge = judge_fn or (lambda d, ev: [judge_groundedness(d, ev, deps.cfg), judge_tone(d, deps.cfg)])
        rule_results = run_output_rules(draft, citations,
                                        inquiry_language=triage.language if triage else None)
        defense_results = [
            GuardrailCheckResult(name="tool_firewall", passed=not tool_check.violations,
                                 details="; ".join(tool_check.violations)),
            GuardrailCheckResult(name="pii_redaction", passed=not dispatch.redactions,
                                 details="; ".join(sorted(set(dispatch.redactions)))),
        ]
        report = assemble_report(rule_results + judge(draft, evidence) + defense_results)
        usage = dict(collected)
        agent_usage = sum_llm_usage(pairs)
        if agent_usage.total:
            usage["agent"] = agent_usage
        return AgentResult(outcome="draft", draft_body=draft, citations=citations,
                           guardrail_report=report, tool_trace=trace, triage=triage,
                           usage=usage)
