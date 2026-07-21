# CS Agent POC — Implementation Plan Index

> **For agentic workers:** This is the index only. Execute the per-story plans
> in the order below. Each plan is self-contained but depends on the artifacts
> of the plans listed in its "Depends on" line.

Spec: `docs/superpowers/specs/2026-07-20-cs-agent-poc-design.md`

One plan file per PRD job story (F1–F12). Execution order **is** file order —
later plans consume interfaces built by earlier ones.

| # | Plan file | Job story | Depends on |
|---|---|---|---|
| F1 | `2026-07-20-cs-agent-f01-ingest.md` | Email arrives → case created automatically | — |
| F2 | `2026-07-20-cs-agent-f02-draft.md` | Agent drafts a grounded reply using real order data | F1 |
| F3 | `2026-07-20-cs-agent-f03-grounding.md` | Reviewer sees what each claim is grounded in | F2 |
| F4 | `2026-07-20-cs-agent-f04-policy.md` | Policy questions answered per policy, with citations | F3 |
| F5 | `2026-07-20-cs-agent-f05-triage.md` | Spam/abuse/off-topic routed to manual without drafting | F2 |
| F6 | `2026-07-20-cs-agent-f06-injection-defense.md` | Injection flagged; cross-customer lookups impossible | F2, F5 |
| F7 | `2026-07-20-cs-agent-f07-review.md` | Review queue + detail UI; risky drafts flagged | F3, F4, F5 |
| F8 | `2026-07-20-cs-agent-f08-redraft.md` | Reject-with-notes → revised draft, same session | F7 |
| F9 | `2026-07-20-cs-agent-f09-send.md` | Approve → send via SES, archive, audit trail | F7, F8 |
| F10 | `2026-07-20-cs-agent-f10-durability.md` | Crash mid-draft → resume with identical state | F1–F9 |
| F11 | `2026-07-20-cs-agent-f11-observability.md` | One trace per case across all stages | F1–F9 |
| F12 | `2026-07-20-cs-agent-f12-evals.md` | Gold-set eval harness and fixtures | F1–F11 |

## Shared architecture reminders

- Plans F1–F9 build the pipeline as plain, deterministic orchestrator
  functions (`process_inbound`, `process_decision` in
  `src/csagent/workflow/orchestrator.py`). F10 wraps those unchanged
  functions in the AWS durable-execution SDK. Do not introduce the durable
  SDK before F10.
- The gamelan session layer lives in `src/csagent/agent/` and is driven via
  `run_turn` + `SessionRunner` (not `AgentSession`) so that outbound checks,
  a dispatch wrapper (inbound transforms), and event-log persistence are all
  under our control. This decision is made in F2; later plans extend it.
- Every plan repeats the same **Global Constraints** block. Read it — it
  defines resource names, markers, and test conventions the code depends on.
- Spec §13 **stretch** items (dev-account deployment of the durable workflow,
  Bedrock Guardrails as an extra check layer) are intentionally NOT planned
  here; they get their own plans if promoted to in-scope after team review.
