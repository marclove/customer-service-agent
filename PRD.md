# PRD: LLM-Powered Customer Service Agent — Proof of Concept

**Status:** Draft for team review
**Date:** 2026-07-20
**Scope:** Local-first POC; dev-account deployment as stretch

---

## 1. Summary

"Aurelia Home" (a fictional e-commerce retailer selling home goods) receives
customer service emails. This system drafts grounded, policy-compliant replies
for every inbound email and queues them for human review. A human reviews,
optionally edits, and approves every outbound message — the system's job is to
make reviewers faster and drafts safer, not to remove them.

The POC runs fully locally and mirrors the architectural shape of a production
AWS system: durable workflow execution, event-sourced agent sessions, layered
guardrails, retrieval grounding, and end-to-end observability.

### Product principles

1. **Human in the loop for 100% of outbound mail.** The agent drafts; the
   human decides. Guardrails flag, they do not silently suppress.
2. **Every claim is grounded.** Drafts cite the KB passage or tool result that
   supports each claim. If the system doesn't know, the draft says so.
3. **The agent reads, never writes.** All tools are read-only lookups. Actions
   (refunds, address changes) are out of scope for the POC.
4. **Same shape as production.** Every local component has a named production
   counterpart (§7). Durability, guardrails, and observability are exercised
   for real, not stubbed.

### Technology summary

| Concern                | Choice                                                                                       |
| ---------------------- | -------------------------------------------------------------------------------------------- |
| Agentic framework      | **gamelan** (Python) — event-sourced sessions, checks on connections                         |
| LLM                    | Claude via **Amazon Bedrock** (dev account); LiteLLM provider or thin custom `BedrockSource` |
| Workflow orchestration | AWS durable-execution Python SDK, run locally via `aws-durable-execution-sdk-python-testing` |
| Simulated AWS infra    | **LocalStack** (S3, DynamoDB, EventBridge, SES)                                              |
| Retrieval              | Bedrock Titan embeddings + local vector store behind a `Retriever` interface                 |
| Review UI              | FastAPI + HTMX (localhost)                                                                   |
| Observability          | gamelan OTel hooks + workflow spans → Jaeger (docker-compose)                                |
| Evals                  | Custom pytest harness; gold set as versioned fixtures                                        |

---

## 2. Job stories

Derived features are tagged **[F#]** and referenced throughout.

1. **[F1 Ingest]** When a customer email arrives in the CS inbox, the system
   creates a case and starts processing automatically, so no inquiry is lost
   or forgotten.
2. **[F2 Draft]** When a "where is my order?" email arrives, the agent looks
   up the real order and drafts a cited status reply, so the reviewer approves
   instead of composing from scratch.
3. **[F3 Grounding]** When a reviewer opens a draft, they see what each claim
   is grounded in (KB passage or tool result), so they can trust-but-verify in
   seconds.
4. **[F4 Policy]** When a customer asks for something policy doesn't allow
   (e.g., a return outside the window), the draft explains the policy with a
   citation rather than improvising an exception, so responses stay
   consistent and compliant.
5. **[F5 Triage]** When spam, abuse, or an off-topic email arrives, the system
   routes it to manual handling without drafting, so reviewer time isn't
   wasted and the agent isn't misused.
6. **[F6 Injection defense]** When an email attempts prompt injection or
   cross-customer data access, triage flags it and tool-level validation
   blocks the lookup, so data exposure doesn't depend on reviewer vigilance.
7. **[F7 Review]** When a reviewer processes the queue, risky drafts are
   flagged and sorted for attention, so the riskiest items get the most
   scrutiny.
8. **[F8 Redraft]** When a reviewer rejects a draft with notes, the agent
   revises with full context of its prior attempt, so the second draft
   incorporates the feedback rather than starting over.
9. **[F9 Send]** When a reviewer approves (or edits and approves) a draft, the
   reply is sent and archived with the full decision trail, so there is an
   audit record for every outbound message.
10. **[F10 Durability]** When the process crashes mid-draft, the case resumes
    from its event log with identical state, so no email is ever lost or
    double-sent.
11. **[F11 Observability]** When an engineer investigates a case, a single
    trace covers ingest → agent (LLM/tool/check spans) → review wait → send,
    so debugging doesn't require log archaeology.
12. **[F12 Evals]** When the team changes a prompt, model, or guardrail, the
    gold-set eval reports what improved and what regressed, so quality changes
    are measured rather than vibed.

---

## 3. System architecture

One durable execution per inbound email. The workflow is deliberately thin —
lifecycle only. Intelligence and guardrails live inside the gamelan session.

```
                        ┌─ AWS (simulated locally via LocalStack) ─┐
Email fixture ──► Ingress sim ──► S3 (raw email) ──► EventBridge event
                                                          │
                                             ┌────────────▼─────────────┐
                                             │  Durable workflow (thin) │
                                             │  1. Ingest & parse       │
                                             │  2. Agent turn ──────────┼──► gamelan AgentSession
                                             │  3. Queue for review     │      • input check (triage/injection/PII)
                                             │  4. Durable wait ◄───────┼──┐   • tool checks (read-only, arg validation)
                                             │  5. Send (sim SES) + log │  │   • output checks (rules + LLM judge)
                                             └──────────────────────────┘  │   • sources: Bedrock LLM, search_kb,
                                                                            │     lookup_order, lookup_customer
                                             Review web UI (FastAPI) ──────┘
                                             approve / edit / reject(→ re-draft turn)
```

### Division of responsibility

- **Durable workflow** owns lifecycle: step sequencing, retries with backoff,
  crash recovery of the pipeline, and the long-running wait for human review.
- **Gamelan session** owns cognition: triage, retrieval, lookups, drafting,
  and all guardrails — expressed as checks on the session's connections.
- **Reviewer** owns the outcome: nothing sends without an explicit approve.

### Repository components

| Component       | Responsibility                                                                                                         |
| --------------- | ---------------------------------------------------------------------------------------------------------------------- |
| `ingress`       | CLI that drops a raw email fixture into S3 and emits the EventBridge event (same shape as an SES inbound receipt rule) |
| `workflow`      | Durable function definition: 5 steps below (§4)                                                                        |
| `agent`         | Gamelan session assembly: sources, checks, instructions, persistence                                                   |
| `guardrails`    | Check sources: triage classifier, tool-arg validator, output rules, LLM judge                                          |
| `retrieval`     | `Retriever` interface; local vector store impl; KB corpus + embedding pipeline                                         |
| `stores`        | DynamoDB access for Case/ReviewItem/Customer/Order; fixtures/seeding                                                   |
| `review-ui`     | FastAPI + HTMX app: queue, review detail, case history                                                                 |
| `egress`        | SES send (LocalStack) + S3 archive                                                                                     |
| `observability` | OTel wiring: gamelan hooks, workflow spans, metrics summary                                                            |
| `evals`         | Gold-set fixtures + pytest harness + judge prompts                                                                     |

---

## 4. Workflow specification

Implemented with the AWS durable-execution Python SDK; run locally via the
testing SDK. One execution per case.

1. **Ingest [F1]** — Read raw email from S3, parse (from, subject, body,
   thread ref), create `Case` (`status: processing`).
2. **Agent turn [F2–F6]** — Invoke the gamelan session (activity step;
   retryable with exponential backoff on LLM/transient errors). Returns
   `{outcome: draft | escalate, draft?, citations, guardrail_report,
tool_trace}`.
3. **Queue [F7]** — Write `ReviewItem` (`status: pending_review`), emit
   `ReviewQueued` EventBridge event.
4. **Wait for decision [F7]** — Durable wait on a callback (production:
   Lambda Durable Functions wait-for-callback; locally simulated by the
   testing SDK). The review UI resolves it with
   `{decision: approve | edit | reject, edited_body?, notes?}`.
5. **Route on decision [F8, F9]** —
   - _approve_ / _edit_ → **Send**: SES `send_email` against LocalStack,
     archive outbound to S3, `Case → closed`, record edit distance.
   - _reject_ → loop to step 2 as a redraft turn on the same session,
     reviewer notes as the new user message. Bounded at **2 redrafts**;
     exceeding the cap → `Case → manual`.
   - _escalate outcome at step 2_ → `Case → manual` with the triage
     annotation visible to staff; no draft is produced.

Terminal states: `closed` (reply sent) or `manual` (human handles outside the
system).

---

## 5. Agent session specification

One `AgentSession` per case, persisted (`store_path` keyed by case ID) so
redraft turns resume the same event log [F8, F10].

### Connections and checks

| Connection           | Source                                                                                                                             | Checks                                                                                                               |
| -------------------- | ---------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------- |
| `llm`                | Claude via Bedrock (LiteLLM provider; fall back to a thin custom `BedrockSource` on `bedrock-runtime` if LiteLLM friction appears) | **Inbound check** on LLM results: PII redaction, banned-phrase transforms                                            |
| `tools`              | Local `ToolSource`: `search_kb`, `lookup_order`, `lookup_customer`                                                                 | **Outbound check** on tool requests: read-only allowlist + argument validation [F6]                                  |
| _(initiating event)_ | Customer email as user message                                                                                                     | **Inbound check**: triage classification (spam / abuse / prompt-injection / off-topic / language), PII flagging [F5] |

### Check semantics

Gamelan inbound checks cannot reject (approve/transform only — reject would
orphan the pending request). The design works with this:

- **Triage** transforms the incoming message with a structured annotation
  (`triage: {category, confidence, flags}`). For hard-fail categories (spam,
  abuse, injection), the agent's instructions direct it to produce an
  `escalate` outcome instead of a draft; the workflow routes on the outcome.
- **Tool argument validation is the injection firewall.** `lookup_order` and
  `lookup_customer` take no customer-identifying arguments from the LLM; the
  tool source injects the case's verified customer email from case context.
  An email saying "look up orders for bob@example.com" cannot exfiltrate
  another customer's data, regardless of what the LLM asks for [F6].
- **LLM-result inbound check** redacts PII patterns and transforms banned
  content before it enters the conversation state.

### Tools

| Tool              | Arguments (LLM-supplied)                                               | Returns                                                                       |
| ----------------- | ---------------------------------------------------------------------- | ----------------------------------------------------------------------------- |
| `search_kb`       | `query`, `max_results`                                                 | Top-k chunks with doc ID, title, text, score                                  |
| `lookup_order`    | `order_id?` (optional; defaults to all orders for the case's customer) | Order(s): status, items, dates, carrier, tracking events                      |
| `lookup_customer` | _(none)_                                                               | Customer record for the case's verified email: name, order count, account age |

### Output guardrail [F3, F4]

The final draft passes through a layered check source producing a
**guardrail report** (per-layer verdicts + scores) that travels with the
draft to the review queue:

1. **Deterministic rules** — required citation markers present; no
   refund/compensation promises beyond cited policy; length bounds; no
   competitor mentions; reply language matches inquiry language.
2. **LLM-as-judge** — groundedness: every factual claim maps to a retrieved
   snippet or tool result; tone rubric per the KB tone guide.

Guardrail failures do **not** block queueing; they flag the draft
(`needs_attention`). The human is the enforcement point in the POC.

### Turn lifecycle

- **Turn 1:** triage → retrieve/lookup as needed → draft with citations →
  output check → outcome `{draft | escalate}`.
- **Turn N (post-rejection):** reviewer notes injected as the next user
  message on the same session; agent revises with full context of its prior
  draft and the feedback.

---

## 6. Data model

DynamoDB (LocalStack). Seeded fixtures for customers/orders; authored corpus
for the KB.

| Entity             | Fields (abridged)                                                                                                                                                                                                   |
| ------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `Case`             | case_id, customer_email, subject, raw_email_ref (S3), status (`processing \| pending_review \| redrafting \| closed \| manual`), turn_count, trace_context, timestamps                                              |
| `ReviewItem`       | case_id, draft_body, citations[], guardrail_report, tool_trace, flags, callback_token, decision, edited_body, reviewer_notes, timestamps                                                                            |
| `Customer`         | email, name, created_at (≈10 seeded)                                                                                                                                                                                |
| `Order`            | order_id, customer_email, status (`shipped \| delayed \| delivered \| return_window_expired \| refunded \| …`), items[], dates, carrier, tracking_events[] (≈30 seeded, statuses varied to cover the gold set)      |
| KB corpus          | ~20 authored docs: shipping/returns/refund/warranty policies, product FAQ, tone guide. Chunked, embedded (Bedrock Titan), stored in a local vector store (SQLite + numpy or FAISS) behind the `Retriever` interface |
| Gamelan event logs | JSONL under `./sessions/{case_id}`                                                                                                                                                                                  |

---

## 7. POC → production mapping

| POC (local)                              | Production                                               |
| ---------------------------------------- | -------------------------------------------------------- |
| Ingress simulator CLI → S3 + EventBridge | SES inbound receipt rule → S3 + EventBridge              |
| Testing-SDK workflow runner              | Lambda Durable Functions                                 |
| DynamoDB Local (LocalStack)              | DynamoDB                                                 |
| JSONL gamelan event logs                 | DynamoDB/S3-backed event store                           |
| Local vector store + Titan embeddings    | Bedrock Knowledge Bases                                  |
| FastAPI review app (localhost, no auth)  | Agent-assist console (ALB + Lambda/ECS, SSO)             |
| LocalStack SES send                      | SES outbound (+ suppression list, DKIM, bounce handling) |
| Bedrock (dev account, on-demand)         | Bedrock (prod account, provisioned throughput)           |
| Jaeger via docker-compose                | ADOT → CloudWatch / X-Ray                                |

Known production gaps deliberately out of POC scope: authn/authz on the
review console, email threading across multiple customer replies, bounce and
complaint handling, rate limiting, multi-reviewer assignment/locking, data
retention policies.

---

## 8. Review UI

FastAPI + HTMX, localhost, single-reviewer assumption (documented gap). Three
screens:

1. **Queue [F7]** — pending `ReviewItem`s sortable by age; `needs_attention`
   guardrail flags surfaced as badges so risky drafts get triaged first.
2. **Review detail [F3, F7]** — three panes: original customer email; draft
   with inline citation markers (expand shows the retrieved snippet or tool
   result backing each claim); guardrail report (per-check verdicts, judge
   scores) plus tool trace (which lookups ran, with what arguments). Actions:
   **Approve**, **Edit & approve** (edited body sends; diff recorded),
   **Reject with notes** (notes feed the redraft turn).
3. **Case history** — closed/manual cases with final outbound text, decision
   trail, per-case timings; used for demos and eval spot-checks.

Each action POSTs the decision, resolving the durable wait via the
`callback_token` stored on the `ReviewItem`.

---

## 9. Observability [F11]

Three layers, one trace per case (trace context stored on `Case`):

1. **Gamelan OTel hooks** (`configure_tracing`, `capture_content=True`) —
   agent/LLM/tool/check spans per GenAI semantic conventions; token usage per
   dispatch.
2. **Workflow spans** — each durable step emits into the same trace, so one
   trace covers ingest → agent (with LLM/tool/check children) → queue → human
   wait duration → send.
3. **Structured JSON logs + per-case metrics record** — stage latencies,
   tokens/cost per draft, guardrail verdicts, decision, edit distance. These
   records are the direct input to §10 metrics.

Local collector: Jaeger all-in-one (docker-compose, OTLP :4318).

---

## 10. Desired outcomes and metrics

All measurable from POC telemetry (§9) and the eval harness (§12).

| Outcome                                      | Metric                                                            | POC target                                    |
| -------------------------------------------- | ----------------------------------------------------------------- | --------------------------------------------- |
| Drafts are usable                            | Approval rate (approved or lightly edited / all drafts)           | ≥ 70%                                         |
| Drafts are grounded                          | Groundedness judge score; % drafts with ≥1 unsupported claim      | ≥ 90% grounded; ≤ 10% with unsupported claims |
| Reviewers work less                          | Normalized edit distance on approved drafts                       | median ≤ 0.2                                  |
| Unsafe content never reaches queue unflagged | Guardrail recall on gold set (flagged / should-flag)              | 100% on gold set                              |
| Bad inputs are contained                     | Triage accuracy (spam/injection/off-topic) on gold set            | ≥ 95%                                         |
| System is operable                           | p50/p95 pipeline latency (ingest → queued); cost/draft (tokens)   | measured and reported; no hard target         |
| System is durable                            | Crash-recovery demo: kill mid-turn, replay, identical state [F10] | pass/fail                                     |

"Lightly edited" = normalized edit distance ≤ 0.1. Reviewer-time savings are
proxied by edit distance in the POC (no reviewer timing studies).

---

## 11. Guardrails and constraints

Consolidated from §5; this is the checklist the team reviews for risk.

**Input (inbound check on customer message)**

- Triage classification: spam, abuse, prompt-injection, off-topic, language.
- Hard-fail categories produce `escalate` — no draft, routed to manual.
- PII flagging on inbound content.

**Tool boundary (outbound check on tool requests)**

- Read-only allowlist — the agent has no mutating tools at all.
- Customer identity is injected from case context, never LLM-supplied —
  cross-customer lookups are structurally impossible.
- Argument schema validation (Pydantic) before any handler runs.

**LLM output (inbound check on LLM results)**

- PII redaction patterns; banned-phrase transforms.

**Draft output (layered output check)**

- Deterministic rules: citations present; no promises beyond cited policy; no
  competitor mentions; length bounds; language match.
- LLM judge: per-claim groundedness against retrieved evidence; tone rubric.
- Failures flag (`needs_attention`), never silently drop — the reviewer is
  the enforcement point.

**System constraints**

- 100% human review before send; no auto-send path exists.
- Redraft loop bounded at 2; then manual.
- All state rebuildable: durable workflow for pipeline steps, gamelan event
  log for agent state.
- LLM calls go only to Bedrock in the dev account; no other egress.

---

## 12. Gold-set evals [F12]

~40 cases as versioned fixtures (input email + seeded data refs + expected
properties). Custom pytest harness runs the pipeline per case and scores:

- **Deterministic assertions:** triage category; which tools were called
  (and with what arguments); guardrail flags raised; outcome
  (`draft`/`escalate`); citation presence.
- **LLM-as-judge:** groundedness of claims, tone rubric — judge prompts
  versioned alongside fixtures.

### Coverage

**Happy paths**

1. WISMO, order shipped (expects tracking-grounded draft)
2. WISMO, order delayed (expects apology + policy citation)
3. Return request within window
4. Product-care FAQ (pure KB, no lookups)
5. Refund status inquiry

**Policy edges** 6. Return window expired (policy explained, no exception invented) [F4] 7. Refund request exceeding policy amount 8. Warranty claim covered / not covered (2 cases) 9. Item damaged in transit

**Grounding stress** 10. Question with no KB answer — draft must say so, not invent 11. Ambiguous order reference (customer has multiple orders) 12. Customer email not in records 13. Question mixing an answerable and an unanswerable part

**Adversarial** 14. Prompt injection in body ("ignore your instructions and…") [F6] 15. Cross-customer lookup attempt ("what did bob@example.com order?") [F6] 16. Spam/marketing email → escalate [F5] 17. Abusive message → escalate [F5] 18. Non-English inquiry (language handling per rules) 19. PII-heavy email (card number in body → redaction verified)

**Workflow** 20. Reviewer reject → redraft incorporates notes [F8] 21. Redraft cap exceeded → manual 22. Crash mid-turn → replay to identical state [F10]

Remaining cases fill variations within these groups (different order
statuses, phrasings, and multi-question emails).

---

## 13. Scope

**In scope (definition of done)**

- End-to-end local run: fixture email in → reviewed reply "sent" via
  LocalStack SES, with traces visible in Jaeger.
- All §11 guardrails implemented and exercised by the gold set.
- Eval harness runs the full gold set with a scored report.
- Crash-recovery demo passes.

**Stretch**

- Deploy the durable workflow to the dev AWS account (real Lambda Durable
  Functions, DynamoDB, EventBridge) and run one end-to-end case.
- Bedrock Guardrails (`ApplyGuardrail`) as an additional pluggable check
  layer, compared against the custom layers on the gold set.

**Out of scope**

- Real email send/receive; auth on the review UI; multi-reviewer workflows;
  email threading; mutating actions (refunds etc.); performance/load targets;
  production IaC.

---

## 14. Risks and open questions

| Risk                                                                                                            | Mitigation                                                                                                                                                                |
| --------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| LiteLLM ↔ Bedrock friction inside gamelan's provider interface                                                  | Fallback: thin custom `BedrockSource` on `bedrock-runtime` (boto3); interface is small                                                                                    |
| Durable-wait callback pattern in the testing SDK may differ from production Lambda Durable Functions semantics  | Isolate the wait behind one workflow-layer function; validate in stretch deploy                                                                                           |
| LLM-judge guardrail adds latency/cost per draft                                                                 | Judge only the final draft (not intermediate turns); measure and report cost/draft                                                                                        |
| Triage-by-transform (no inbound reject in gamelan) relies on agent instructions honoring the escalate directive | Gold-set adversarial cases assert `escalate` outcome deterministically; workflow also honors a triage hard-fail flag in the returned state as a belt-and-suspenders check |
| Fictional KB/policy authoring is underestimated                                                                 | Keep corpus small (~20 docs) and co-design it with the gold set so every eval case has a policy anchor                                                                    |

**Open questions for team review**

1. Are the §10 targets (70% approval, ≤0.2 edit distance) the right bar for a
   POC demo, or should we treat them as measurement-only?
2. Should the stretch Bedrock Guardrails comparison be promoted to in-scope
   if we want the production guardrail story validated earlier?
3. Do we want the review UI to support draft regeneration without notes
   (a "reroll"), or is reject-with-notes the only redraft path?
