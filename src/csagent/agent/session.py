from pathlib import Path

from gamelan import (
    Connection,
    JsonlEventLog,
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
from csagent.guardrails.report import assemble_report
from csagent.guardrails.triage import HARD_FAIL, classify_email
from csagent.models import AgentResult, Case, Citation, TriageAnnotation


def session_log_path(cfg: Config, case_id: str) -> Path:
    return Path(cfg.sessions_dir) / f"{case_id}.jsonl"


def user_message(text: str) -> dict:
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


def _build_router(case: Case, deps: Deps, trace: list[dict], evidence: list[Citation], llm_source=None) -> Router:
    llm = llm_source or _default_llm_source(deps)
    tools = build_tool_source(case, deps, trace, evidence)
    return Router([Connection("llm", llm), Connection("tools", tools)])


def _default_llm_source(deps: Deps):
    # Lazy import: the litellm provider (and its dependency) is only needed
    # for real Bedrock turns. Tests always inject an llm_source.
    from gamelan.providers.litellm import LiteLLMSource

    return LiteLLMSource(model=f"bedrock/{deps.cfg.bedrock_model_id}")


def load_or_create_runner(case: Case, router: Router, cfg: Config):
    """Return (runner, log). If a session log exists, REPLAY it so the runner
    resumes with prior-turn state (F8 redraft, F10 crash-recovery)."""
    path = session_log_path(cfg, case.case_id)
    config = SessionConfig(router.topology())
    if path.exists():
        log = JsonlEventLog.open(path)
        runner = SessionRunner.resume(stdlib(), config, log.load())
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        log = JsonlEventLog.create(path)
        runner = SessionRunner(stdlib(), config)
    return runner, log


def extract_last_text(runner: SessionRunner) -> str:
    messages = runner.get_state().get("messages") or []
    if not messages:
        return ""
    last = messages[-1]
    parts = last["parts"] if isinstance(last, dict) else last.parts
    return "\n".join(p.get("text", "") for p in parts if p.get("kind") == "text").strip()


async def run_agent_turn(case: Case, message: str, deps: Deps, llm_source=None, judge_fn=None,
                         triage_fn=None) -> AgentResult:
    triage: TriageAnnotation | None = None
    if case.turn_count == 0:
        do_triage = triage_fn or (lambda s, b: classify_email(s, b, deps.cfg))
        triage = do_triage(case.subject, message)
        if triage.category in HARD_FAIL:
            return AgentResult(outcome="escalate", triage=triage)

    trace: list[dict] = []
    evidence: list[Citation] = []
    router = _build_router(case, deps, trace, evidence, llm_source)
    runner, log = load_or_create_runner(case, router, deps.cfg)

    text = first_message(case, message, triage) if case.turn_count == 0 else message
    events = await run_turn(runner, router, [], "LlmResponse", user_message(text))
    for pair in to_pairs(events):
        log.append(pair)

    deps.cases.increment_turn(case.case_id)
    draft = extract_last_text(runner)
    citations = extract_citations(draft, evidence)
    judge = judge_fn or (lambda d, ev: [judge_groundedness(d, ev, deps.cfg), judge_tone(d, deps.cfg)])
    rule_results = run_output_rules(draft, citations,
                                    inquiry_language=triage.language if triage else None)
    report = assemble_report(rule_results + judge(draft, evidence))
    return AgentResult(outcome="draft", draft_body=draft, citations=citations,
                       guardrail_report=report, tool_trace=trace, triage=triage)
