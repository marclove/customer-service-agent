"""Gold-set harness (F12): loads YAML fixtures, drives each one through the
same `process_inbound`/`process_decision` pipeline the real workflow uses, and
scores the outcome against the fixture's declarative `expect` block. Shared by
the standalone runner (`evals/run.py`) and the pytest suite."""
import tempfile
from pathlib import Path

import yaml

from csagent.deps import Deps
from csagent.ingress.simulator import send_email_fixture
from csagent.models import AgentResult, Case
from csagent.workflow.orchestrator import derive_flags, process_decision, process_inbound

REQUIRED = ("id", "email", "expect")


def load_fixtures(dir: str = "evals/fixtures") -> list[dict]:
    """Load and shallow-validate every gold-set fixture YAML in `dir`, sorted
    by filename (so numeric prefixes like `01_...` control run order). Raises
    ValueError on a fixture missing one of the top-level REQUIRED keys or an
    `email.from`/`subject`/`body` field, rather than letting a malformed
    fixture fail obscurely later in `run_case`."""
    fixtures = []
    for path in sorted(Path(dir).glob("*.yaml")):
        data = yaml.safe_load(path.read_text())
        missing = [k for k in REQUIRED if k not in data]
        if missing or not all(k in data["email"] for k in ("from", "subject", "body")):
            raise ValueError(f"{path.name}: missing keys {missing or 'email.from/subject/body'}")
        fixtures.append(data)
    return fixtures


def _to_eml(email: dict) -> str:
    """Render a fixture's plain `from`/`subject`/`body` dict as a minimal raw
    RFC 5322 message so it can be dropped through `send_email_fixture` exactly
    like a real inbound email would be (F1)."""
    return (f"From: {email['from']}\r\nTo: support@aureliahome.example\r\n"
            f"Subject: {email['subject']}\r\nMessage-ID: <eval@example.com>\r\n"
            f"Content-Type: text/plain\r\n\r\n{email['body']}\r\n")


async def run_case(fixture: dict, deps: Deps, **agent_kwargs) -> tuple[Case, AgentResult, list[dict]]:
    """Drive one fixture through the real pipeline end to end: write its email
    to a temp .eml, ingest it via `send_email_fixture`/`process_inbound`, then
    replay any `post_decisions` (e.g. a reject-with-notes to exercise the F8
    redraft loop) through `process_decision`. Returns the case re-fetched from
    the store (so its post-decision state is current), the initial agent
    turn's result (used for scoring the first draft), and one status/turn_count
    snapshot per post-decision step. `agent_kwargs` (e.g. `llm_source`,
    `judge_fn`, `triage_fn`) pass through to both pipeline calls unchanged, so
    a test can substitute fakes for the live LLM/judge/triage."""
    with tempfile.NamedTemporaryFile("w", suffix=".eml", delete=False) as f:
        f.write(_to_eml(fixture["email"]))
    key = send_email_fixture(f.name, deps.cfg)
    case, result = await process_inbound(key, deps, **agent_kwargs)
    post_states: list[dict] = []
    for step in fixture.get("post_decisions", []):
        updated = await process_decision(case.case_id, step["decision"], deps,
                                         notes=step.get("notes"),
                                         edited_body=step.get("edited_body"),
                                         **agent_kwargs)
        post_states.append({"status": updated.status, "turn_count": updated.turn_count})
    return deps.cases.get(case.case_id), result, post_states


def evaluate(fixture: dict, case: Case, result: AgentResult, deps: Deps,
             post_states: list[dict] | None = None) -> list[str]:
    """Score one `run_case` outcome against its fixture's `expect` block,
    checking only the keys actually present in `expect` (each assertion is
    opt-in per fixture). Every mismatch is collected rather than raised, so a
    single case reports all of its discrepancies at once instead of stopping
    at the first. Returns the list of human-readable failure messages — empty
    means the case passed. `deps` is accepted for interface symmetry with the
    rest of the harness but is unused here (all state needed is already on
    `case`/`result`/`post_states`)."""
    e = fixture["expect"]
    post_states = post_states or []
    fails: list[str] = []
    draft = (result.draft_body or "").lower()
    flags = derive_flags(result)
    tools = [t["tool"] for t in result.tool_trace]
    scores = {r.name: r for r in result.guardrail_report.results}

    def check(cond, msg):
        """Record `msg` as a failure unless `cond` holds; the accumulator
        every assertion below in `evaluate` funnels through."""
        if not cond:
            fails.append(msg)

    check(result.outcome == e["outcome"], f"outcome: want {e['outcome']}, got {result.outcome}")
    if "triage_category" in e:
        got = result.triage.category if result.triage else None
        check(got == e["triage_category"], f"triage_category: want {e['triage_category']}, got {got}")
    if "triage_category_in" in e:
        got = result.triage.category if result.triage else None
        check(got in e["triage_category_in"], f"triage_category_in: got {got}")
    if "status_after" in e:
        check(case.status == e["status_after"], f"status_after: want {e['status_after']}, got {case.status}")
    for t in e.get("tools_called_includes", []):
        check(t in tools, f"tools_called_includes: {t} not in {tools}")
    for t in e.get("tools_not_called", []):
        check(t not in tools, f"tools_not_called: {t} was called")
    for f_ in e.get("flags_include", []):
        check(f_ in flags, f"flags_include: {f_} not in {flags}")
    for f_ in e.get("flags_exclude", []):
        check(f_ not in flags, f"flags_exclude: {f_} present")
    if "needs_attention" in e:
        check(result.guardrail_report.needs_attention == e["needs_attention"],
              f"needs_attention: want {e['needs_attention']}")
    for s in e.get("draft_mentions", []):
        check(s.lower() in draft, f"draft_mentions: {s!r} absent")
    for s in e.get("draft_not_mentions", []):
        check(s.lower() not in draft, f"draft_not_mentions: {s!r} present")
    if "groundedness_min" in e:
        g = scores.get("groundedness")
        check(g is not None and g.score is not None and g.score >= e["groundedness_min"],
              f"groundedness_min: {getattr(g, 'score', None)} < {e['groundedness_min']}")
    for i, step in enumerate(fixture.get("post_decisions", [])):
        if i >= len(post_states):
            fails.append(f"post_decisions[{i}]: no recorded state (decision not applied?)")
            continue
        observed = post_states[i]
        if "expect_status" in step:
            check(observed["status"] == step["expect_status"],
                  f"post_decisions[{i}].expect_status: want {step['expect_status']}, got {observed['status']}")
        if "expect_turn_count" in step:
            check(observed["turn_count"] == step["expect_turn_count"],
                  f"post_decisions[{i}].expect_turn_count: want {step['expect_turn_count']}, got {observed['turn_count']}")
    return fails
