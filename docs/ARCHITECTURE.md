# Architecture — Aurelia Home Customer Service Agent

A guided tour of the codebase for engineers who are new to it. It follows a
single customer email from the moment it arrives to the moment a reply is sent,
introducing each subsystem at the point the request reaches it. Read it
top-to-bottom for the whole story, or jump to a section from the table of
contents.

For getting the system running locally, see [SETUP.md](SETUP.md). For the
product rationale and feature definitions, see [PRD.md](PRD.md).

## Contents

- [The system in one paragraph](#the-system-in-one-paragraph)
- [Design principles](#design-principles)
- [The shape of a request](#the-shape-of-a-request)
- [Part 1 — The journey of a request](#part-1--the-journey-of-a-request)
  - [1. Arrival: ingress and idempotent ingestion](#1-arrival-ingress-and-idempotent-ingestion)
  - [2. The case and its state machine](#2-the-case-and-its-state-machine)
  - [3. The agent turn: drafting a grounded reply](#3-the-agent-turn-drafting-a-grounded-reply)
  - [4. The guardrails: five layers of defense](#4-the-guardrails-five-layers-of-defense)
  - [5. The review queue](#5-the-review-queue)
  - [6. The human decision](#6-the-human-decision)
  - [7. Send, redraft, or escalate](#7-send-redraft-or-escalate)
- [Part 2 — Cross-cutting concerns](#part-2--cross-cutting-concerns)
  - [Durability: one execution per case](#durability-one-execution-per-case)
  - [Observability: one trace per case](#observability-one-trace-per-case)
  - [Persistence: the store layer](#persistence-the-store-layer)
  - [Retrieval: the knowledge base](#retrieval-the-knowledge-base)
  - [Configuration and the AWS-simulation boundary](#configuration-and-the-aws-simulation-boundary)
  - [Testing strategy](#testing-strategy)
- [Part 3 — Local ↔ production mapping](#part-3--local--production-mapping)
- [Part 4 — Map of the repository](#part-4--map-of-the-repository)
- [Where to start reading](#where-to-start-reading)

---

## The system in one paragraph

The system drafts email replies to customer-service inquiries and routes every
one to a human reviewer, who approves, edits, or rejects it before anything is
sent. The mental model that unlocks the whole codebase is a **separation of
three responsibilities**:

- **A thin durable workflow owns the lifecycle** — step sequencing, retries,
  crash recovery, and the long wait for a human decision.
- **An agent session owns cognition** — triage, retrieval, order/customer
  lookups, drafting, and every guardrail.
- **The reviewer owns the outcome** — nothing sends without an explicit approve.

Everything else is in service of those three boundaries. The workflow never
looks inside the agent; it consumes a single typed result object. The agent
never sends email; it produces a draft and a guardrail report. The reviewer
never sees raw model output; they see a draft with its sources and risk flags.

## Design principles

Four principles from the [PRD](PRD.md) drive the design. They're worth
keeping in mind because most non-obvious decisions in the code trace back to
one of them:

1. **Human in the loop for 100% of outbound mail.** The agent drafts; the human
   decides. Guardrails _flag_, they do not silently suppress.
2. **Every claim is grounded.** Drafts cite the KB passage or tool result that
   supports each claim. If the system doesn't know, the draft says so.
3. **The agent reads, never writes.** All tools are read-only lookups. Actions
   like refunds and address changes are deliberately out of scope.
4. **Same shape as production.** Every local component has a named production
   AWS counterpart (see [Part 3](#part-3--local--production-mapping)).
   Durability, guardrails, and observability are exercised for real, not
   stubbed.

## The shape of a request

```mermaid
flowchart TD
  A["Customer email (.eml)"] -->|"ingress sim: S3 put + EventBridge event"| B["Ingestion point"]
  B -->|"claim message_id (idempotency)"| C["Durable execution starts"]
  C --> D["Ingest and parse into a Case"]
  D --> E["Agent turn (session)"]
  E -->|"triage hard-fail"| M["Escalate to manual"]
  E -->|"draft + citations + guardrail report"| F["Queue a ReviewItem"]
  F --> G[["wait_for_callback: human review"]]
  G -->|"reviewer decides"| H{"Decision"}
  H -->|"approve / edit"| I["Send via SES, archive to S3, close"]
  H -->|"reject with notes"| E
  H -->|"reject at max turns"| M
```

---

# Part 1 — The journey of a request

## 1. Arrival: ingress and idempotent ingestion

**Files:** `src/csagent/ingress/simulator.py`, `src/csagent/ingress/parser.py`,
`src/csagent/workflow/ingestion.py`

A request begins as a raw `.eml` file. In production this arrives via an SES
inbound receipt rule; locally, `send_email_fixture` (`ingress/simulator.py`)
stands in for that rule and reproduces its exact shape — a deliberate
**control/content split**:

- **Content path:** the raw message bytes are written to S3
  (`inbound/{uuid}.eml`).
- **Control path:** a lightweight EventBridge event is published carrying only
  metadata — `{bucket, key, message_id}`. No email body rides on the event.

That split matters because the `message_id` on the event lets the next stage
deduplicate _before_ fetching any content — the same reason a real
SES → SNS → SQS → Lambda pipeline carries a pointer, not a payload.

The ingestion point (`workflow/ingestion.py`) is where at-least-once delivery
becomes exactly-once. `ingest_case` calls `deps.processed.claim(message_id)` — a
conditional DynamoDB write on the `cs-processed-messages` table — _before_ doing
any work; a message id that's already been claimed returns `None` and is
dropped. If ingest fails after claiming, the id is `release`d so a redelivery
can retry.

> **Why it's built this way.** Idempotency lives at the true boundary — the
> SQS/ingest edge — not inside the agent turn. Ingestion runs _outside_ the
> durable workflow; durable execution only begins once a `Case` exists. This is
> the standard pattern for making an at-least-once queue safe without trying to
> make every downstream step idempotent.

Parsing is handled by `parse_email` (`ingress/parser.py`), which turns RFC 5322
bytes into a flat `ParsedEmail` (`message_id`, `from_addr`, `subject`, `body`),
preferring the `text/plain` part and normalizing whitespace.

## 2. The case and its state machine

**File:** `src/csagent/models.py`

Every pydantic model that crosses a subsystem boundary lives in one module —
`models.py` owns shapes only, no logic. The unit of work is the **`Case`**, and
its `status` field is the lifecycle state machine the rest of the system drives:

```
processing → pending_review → redrafting → closed
           ↘ manual         ↗           ↘ manual
```

- `processing` — ingested, agent working.
- `pending_review` — a draft is queued for a human.
- `redrafting` — the reviewer rejected with notes; the agent is revising.
- `closed` — a reply was sent (terminal).
- `manual` — routed to a human with no draft, e.g. triaged as spam or hit the
  redraft cap (terminal).

A few other models recur throughout the tour and are worth meeting now:

- **`AgentResult`** — the boundary object the agent hands back to the workflow:
  `outcome` (`draft` or `escalate`), the `draft_body`, its `citations`, the
  `guardrail_report`, the `tool_trace`, and the `triage` annotation. The
  workflow consumes only this; it never reaches into the agent framework.
- **`ReviewItem`** — what a human sees and records: the draft plus its citations,
  guardrail report, tool trace, triage, and risk `flags`; plus the reviewer's
  `decision`, any `edited_body`, `reviewer_notes`, and an `edit_distance` filled
  in at send time.
- **`Citation`** — one traceable source behind a claim: a `marker` (`[1]`), a
  `source_type` (`kb` or `tool`), a `source_id`, and the evidence `snippet`.
- **`GuardrailReport`** — every individual `GuardrailCheckResult` plus a
  rolled-up `needs_attention` flag.

## 3. The agent turn: drafting a grounded reply

**Files:** `src/csagent/agent/session.py`, `agent/tools.py`,
`agent/instructions.py`, `agent/citations.py`, `src/csagent/llm.py`

The agent is built on the **gamelan** framework (a `Router` over named
`Connection`s, driven by `run_turn`). `csagent` supplies the case-bound tools,
the system prompt, citation extraction, and the guardrails around it. The single
entry point is `run_agent_turn(case, message, deps, ...)` in `agent/session.py`.

A turn proceeds like this:

1. **Triage gate (turn 1 only).** On the first turn it classifies the inbound
   email (`legit`/`spam`/`abuse`/`injection`/`off_topic`). If the category is a
   hard-fail (spam, abuse, injection), the turn **short-circuits before any LLM
   or tool call** and returns `AgentResult(outcome="escalate")`. This is the one
   place a guardrail blocks rather than flags — see
   [layer 0](#4-the-guardrails-five-layers-of-defense).
2. **Build the router and tools.** The LLM source is chosen
   (`_default_llm_source` → `chat_model(cfg)` → a LiteLLM source; the import is
   lazy so tests that inject a scripted source never touch it). Three read-only
   tools are wired in.
3. **Resume or create the session.** Each case is one replayable JSONL event log
   under `./sessions/{case_id}.jsonl`. If a log exists it's replayed; otherwise a
   fresh session starts. This single mechanism is what makes both redraft
   (turn 2+) and crash recovery work — they are the same code path, not special
   cases.
4. **Drive the turn.** gamelan runs the LLM/tool loop. A custom dispatch wrapper
   enriches tool requests with their schemas and redacts PII on the model's
   return path (effective against both a scripted double and a live provider's
   response shape).
5. **Assemble the result.** The draft text is extracted, citations are resolved
   against the evidence gathered during the turn, the guardrail report is built,
   and everything is packed into an `AgentResult`.

### Read-only tools with identity out of the model's reach

The three tools (`agent/tools.py`) are all read-only lookups:

- **`search_kb`** — retrieves the top KB chunks for a query; each becomes a
  `kb`-typed `Citation` and is returned to the model _pre-labeled_ with its
  marker.
- **`lookup_order`** — returns an order only if it belongs to the case's
  customer; without an id, lists that customer's orders.
- **`lookup_customer`** — takes no arguments from the model; looks up the case's
  own customer.

> **Why it's built this way.** Customer identity is _structurally_ unreachable
> from the model. The tool argument schemas simply omit identity fields —
> `search_kb` takes only a query, `lookup_order` only an optional order id,
> `lookup_customer` nothing — and every lookup filters on `case.customer_email`,
> which comes from the verified case context, never from the model. A
> prompt-injected "look up order #999 for another customer" has nowhere to put
> the other customer and returns nothing. This is the injection defense,
> and it doesn't depend on the model's cooperation.

### Grounding is a data-shape contract, end to end

Evidence is captured _at tool-call time_: each tool appends a `Citation` to a
shared evidence list as it returns. After the draft is written,
`extract_citations` (`agent/citations.py`) scans it for `[n]` markers, maps each
back to real evidence, and keeps only those actually used — **silently dropping
any marker the model invented**. A hallucinated citation number therefore
produces no citation, which the deterministic `citations_present` rule and the
groundedness judge then flag.

> **Why it's built this way.** The prompt _asks_ for grounded citations; the
> system _verifies_ them independently. The model cannot fake a source into
> existence, because the set of valid markers is defined by what the tools
> actually returned, not by what the model wrote.

### Two LLM paths, one offline seam

There are two distinct uses of the LLM, and both are designed to run offline in
tests:

- The **agent draft/tool loop** goes through gamelan's LLM _source_ interface.
  Real turns use a LiteLLM source; tests inject a scripted double via the
  `llm_source` parameter. The dispatch and text-extraction code speak both the
  scripted and real-provider message shapes, so the same code path runs in both.
- **`llm.py`** is a separate thin LiteLLM wrapper for one-shot completions
  _outside_ the agent session — used by the triage classifier and the LLM
  judges. It includes robust JSON recovery for model replies wrapped in prose or
  code fences. Here the test seam is `judge_fn`/`triage_fn` injection.

## 4. The guardrails: five layers of defense

**Files:** `src/csagent/guardrails/{triage,tool_args,pii,output_rules,judge,report}.py`

Guardrails span the whole turn, from inbound classification to outbound draft
scoring. They converge on a single `GuardrailReport`, and — with one deliberate
exception — they **flag for the reviewer, they never silently drop a draft**.

| Layer                 | Module            | When it runs           | What it does                                                                                                               |
| --------------------- | ----------------- | ---------------------- | -------------------------------------------------------------------------------------------------------------------------- |
| 0 — Triage            | `triage.py`       | Pre-draft (turn 1)     | Classifies the email; a hard-fail category (spam/abuse/injection) escalates to manual with **no draft attempted**.         |
| 1 — Tool-arg firewall | `tool_args.py`    | During each tool call  | Allowlists tools and strips identity arguments at the tool boundary; records every attempt as a violation.                 |
| 2 — PII redaction     | `pii.py`          | On outbound model text | Regex-redacts card numbers and SSNs (`[REDACTED-CARD]`/`[REDACTED-SSN]`); same regexes flag inbound PII in triage.         |
| 3 — Output rules      | `output_rules.py` | Post-draft             | Deterministic checks: citations present, no unauthorized promises, length bounds, no competitor mentions, language match.  |
| 4 — LLM judges        | `judge.py`        | Post-draft             | Two independent one-shot LLM calls scoring groundedness (against the gathered evidence) and tone (against the tone guide). |

The results are folded into one `GuardrailReport` by `assemble_report`
(`report.py`), where `needs_attention = any(check failed)`. Mid-turn
accumulators — tool-firewall violations and PII redactions — are collapsed into
two synthesized check results at the end, so _every_ layer reports through the
same uniform channel.

> **Why it's built this way — two decisions worth calling out.**
>
> **Flag, don't suppress, with a human backstop.** Exactly one guardrail blocks:
> triage escalation, which happens _upstream_ of drafting. Everything
> downstream — a failed groundedness judge, a promise the agent shouldn't have
> made, a stripped identity argument — still produces a draft that reaches the
> queue; it just carries `needs_attention` and human-readable failure details.
> The reviewer is a designed-in enforcement point, which is precisely what lets
> the rest of the checks flag rather than drop.
>
> **Fail-closed judges, fail-open classifier.** Both handle an LLM outage
> without crashing, but they choose opposite defaults based on which error is
> worse. A malformed _judge_ reply fails **closed** (marks the draft as failed)
> — never silently pass an unverified draft. A _triage_ parse error fails
> **open** (treats the mail as legit and routes it to drafting) — never block a
> legitimate customer over a classifier hiccup, because the human reviewer will
> still see it.

## 5. The review queue

**Files:** `src/csagent/workflow/orchestrator.py` (`step_queue`),
`src/csagent/review_ui/`

When the agent produces a draft, `step_queue` builds a `ReviewItem` — draft,
citations, guardrail report, tool trace, triage, derived risk `flags`, and a
fresh opaque `callback_token` — persists it, moves the case to `pending_review`,
and emits a `ReviewQueued` event.

The reviewer-facing surface is a small FastAPI app (`review_ui/app.py`) with
three views:

- **Queue** (`/`) — every draft awaiting a decision, each row showing a risk
  badge, guardrail summary, flags, and triage category.
- **Case detail** (`/case/{id}`) — the customer's email, the draft, each claim's
  source (KB vs tool), the guardrail report, the tool trace, and the decision
  form.
- **History** (`/history`) — closed cases with the decision trail and what was
  actually sent, including a draft→sent diff.

![The review console queue: drafts pending review, each row showing risk level, guardrail pass/fail counts, the flags that fired, turn number, and triage category.](images/review-console.png)

The queue above is the reviewer's landing page: each row distills a whole
guardrail report into an at-a-glance risk badge, a pass/fail count, and the
named checks that fired, so a reviewer can triage the worst drafts first without
opening them.

Opening a case gives the reviewer everything needed to make the call in one view:

![The case-detail view for a refund inquiry: the customer's email, the drafted reply with inline citation markers, a citations panel with one tool source and one KB source, the full guardrail report (groundedness and tone failing, deterministic checks passing), the tool trace, and the approve/edit/reject decision form.](images/case-detail.png)

Notice how the pieces from [Part 1](#part-1--the-journey-of-a-request) surface
together here. The `[1]`/`[2]` markers in the draft resolve to a **tool**
citation (`lookup_order:O-3002`) and a **KB** citation (`refund-policy#0`) — the
grounding contract from
[section 3](#grounding-is-a-data-shape-contract-end-to-end) made visible. The
guardrail table shows every layer reporting through the same channel: the
deterministic rules pass, `tool_firewall` and `pii_redaction` pass, while the two
LLM judges fail and name the specific claim and phrasing at issue. Nothing is
suppressed — the draft reaches the reviewer carrying `needs attention` and the
evidence behind it.

Presentation logic (risk level, guardrail summary, edit-distance formatting)
lives in a pure, unit-tested `review_ui/presenters.py`, registered as Jinja
filters — kept separate from the app so it's testable without a server.

## 6. The human decision

**File:** `src/csagent/review_ui/app.py` (`decide` route)

The decision form posts `decision` (approve/edit/reject), an optional
`edited_body`, optional `notes`, and the `callback_token`. The route branches on
how the case is running:

- A **durable** case's review wait is the workflow's own `wait_for_callback`, so
  the route resolves it via `resume_case` (the local analogue of Step Functions
  `SendTaskSuccess`) and must _not_ also run the decision pipeline directly. It
  first re-checks the case status and token, so a stale or already-decided
  resubmission is an idempotent no-op.
- A **non-durable** case (the eval harness or an interactive driver) has no
  workflow to resume, so the route drives `process_decision` itself.

> **Why it's built this way.** The same reviewer UI drives both the durable
> production-shaped path and the lightweight synchronous path used by tests and
> evals, without the templates knowing which is which. The token check makes the
> outward-facing action safe against double-submits and browser refreshes.

## 7. Send, redraft, or escalate

**Files:** `src/csagent/workflow/orchestrator.py` (`process_decision`,
`step_send`), `src/csagent/egress/sender.py`

`process_decision` applies the reviewer's choice:

- **Approve / edit → send.** `step_send` sends the reply via simulated SES
  (`send_reply`) and writes a JSON audit record to the outbound S3 archive
  (`archive_outbound`) capturing the recipient, subject, body, SES message id,
  and timestamp. It records the **edit distance** between the original draft and
  what was sent (0.0 for a plain approve, higher the more the reviewer changed),
  and closes the case.
- **Reject with notes, under the cap → redraft.** The case goes to
  `redrafting`; the agent runs another turn with a synthetic prompt carrying the
  reviewer's notes, resuming the same session log so it has full context of its
  prior attempt, and re-queues.
- **Reject at the turn cap → manual.** After the bounded number of attempts, the
  case routes to a human instead of looping forever.

The redraft loop and crash recovery both rely on the resumable session log
introduced in [section 3](#3-the-agent-turn-drafting-a-grounded-reply) — the
agent picks up exactly where it left off.

---

# Part 2 — Cross-cutting concerns

These subsystems don't sit at one point in the request flow; they wrap the whole
lifecycle.

## Durability: one execution per case

**File:** `src/csagent/workflow/durable.py`; demo: `scripts/crash_demo.py`

Each case runs as one durable execution on the AWS durable-execution SDK (with
its in-process testing harness locally). The workflow is deliberately thin — the
[same five steps](#the-shape-of-a-request) as the synchronous orchestrator,
wrapped as durable activities. The interesting part is the **human-review
checkpoint**: the workflow suspends on `wait_for_callback` and does not hold a
process open while it waits.

Because the local testing SDK is synchronous, cross-process resumption is bridged
with a **persistent execution store** per case on disk. `start_case_sync` drives
the workflow to the first callback and then tears the in-memory stack down —
suspend state lives on disk. When a reviewer decides, `resume_case_sync` rebuilds
a fresh stack against the same store (exactly as a separate process would) and
resolves the callback with `send_callback_success`. If there's no pending
callback, it's an idempotent no-op.

`scripts/crash_demo.py` proves the invariant end-to-end: it drives a case to the
review checkpoint, **destroys all in-memory execution state**, rebuilds a brand-new
stack against the same on-disk store, approves, and verifies the case closed with
**exactly one** archived outbound object. The durable step-once / skip-on-replay
semantics guarantee the send runs exactly once even though the process died
mid-case — **no email lost, none double-sent**.

## Observability: one trace per case

**Files:** `src/csagent/observability/tracing.py`, `observability/metrics.py`

A single distributed trace covers the entire case lifecycle — and it has to span
a process boundary and a potentially multi-hour human wait. The trick: the OTel
trace context is serialized onto `Case.trace_context` at ingest, and
re-extracted when the reviewer's decision arrives later, so the decision-side
spans **continue the same trace** rather than starting a new one. gamelan's
internal LLM/tool/check spans share the same provider, so one trace shows
ingest → agent (with nested model/tool/guardrail spans) → review wait → send.

Metrics are a dependency-free JSONL sink (`metrics.py`): one row per lifecycle
event (`queued`, `decided`) with latencies, flags, and outcomes, queryable
offline without a collector. The durable and synchronous paths emit the _same_
metrics, and durable's replay semantics ensure each is written exactly once.

> **Why it's built this way.** Both tracing and metrics degrade cleanly to
> nothing when not configured — `stage_span` yields `None`, metrics is a plain
> file append — so the pipeline runs fully offline, yet is richly instrumented
> the moment tracing is turned on.

## Persistence: the store layer

**File:** `src/csagent/stores/dynamo.py`

Each store wraps one DynamoDB table behind a small get/put API. Every model is
serialized **whole** into an opaque `data` attribute via `model_dump_json()` and
read back with `model_validate_json()`; only the one or two fields needed for
querying (e.g. `status`, `created_at`) are projected to their own attributes.

> **Why it's built this way.** The schema stays in Python — there's no DynamoDB
> attribute mapping to keep in sync — while server-side filters
> (`list_pending`, `list_terminal`) still work on projected columns without
> deserializing every row. The list queries page through all results, because
> DynamoDB applies its filter _after_ paginating scanned items, so a single scan
> page can silently omit matches.

`ProcessedMessageStore.claim` is the idempotency guard from
[section 1](#1-arrival-ingress-and-idempotent-ingestion): a conditional write on
`message_id` that returns false on a duplicate delivery.

## Retrieval: the knowledge base

**Files:** `src/csagent/retrieval/{build,chunker,embedder,store}.py`, `corpus/`

Grounding needs a knowledge base. The corpus is 11 authored markdown docs
under `corpus/` — returns and refund policy, shipping, damaged items, warranty,
a tone guide, and so on. There are two phases:

- **Build time** (`python -m csagent.retrieval.build`): each doc is chunked by
  greedy paragraph accumulation (`chunker.py`), embedded, and upserted into a
  local vector store. Chunk ids are stable and positional (`returns-policy#0`),
  which makes re-indexing idempotent.
- **Query time**: `search_kb` embeds the query and the store
  (`LocalVectorStore`) does a brute-force cosine scan over a SQLite table of
  JSON-encoded vectors, returning the top _k_ as `RetrievedChunk`s that become
  `kb` citations.

> **Why it's built this way.** `LocalVectorStore` is explicitly a stand-in for
> Bedrock Knowledge Bases — a single SQLite table and a numpy cosine scan, honest
> about being a POC (fine at ~20 docs, needs a real ANN index to scale). The seam
> that makes the swap clean is the _data contract_ (`RetrievedChunk` →
> `Citation`), not the engine. Embeddings go through an `Embedder` protocol whose
> one concrete implementation, `TitanEmbedder`, calls real Bedrock Titan — note
> that embeddings always require live AWS even though chat can run against the
> Anthropic API.

## Configuration and the AWS-simulation boundary

**Files:** `src/csagent/config.py`, `src/csagent/deps.py`,
`src/csagent/bootstrap.py`

`Config` is a dataclass where **every field is environment-overridable** and a
bare `Config()` reads current env vars — constructed fresh per call, never
cached. That's the substitution seam that lets the same code run unchanged
across tests, the eval harness, and the demo, which is why there's no config
injection framework.

Two client factories encode the boundary between simulated and real AWS:

- `aws_client(...)` points boto3 at **LocalStack** with fixed dummy credentials —
  used for S3, DynamoDB, EventBridge, and SES, none of which need real
  credentials.
- `bedrock_client(...)` points at the **real** Bedrock runtime (real
  credentials, no endpoint override) — used only for Titan embeddings.

`Deps` (`deps.py`) is a small dependency container bundling the resolved config,
one store per table, and the KB retriever, so a workflow step or agent turn takes
a single argument and tests can inject fakes. `bootstrap_local` (`bootstrap.py`)
idempotently creates the tables, buckets, and event bus in LocalStack.

## Testing strategy

The test suite (`tests/`) is built around the offline seams described above:

- Agent turns run against **injected scripted LLM sources**, so the real code
  path (router, `run_turn`, guardrails, citation extraction) executes with **no
  network calls**.
- Tests that need the simulated AWS stack are marked `localstack`; tests that
  call a real provider are marked `live` and are **deselected by default**, so
  the standard `pytest` run is free and deterministic.
- The `evals/` directory holds gold-set measurement — separate from the
  suite, because a nondeterministic quality report should never gate CI.

There's also a developer smoke-check script,
`scripts/seed_review_queue.py`, that runs a curated set of emails through the
_real_ pipeline to validate a local setup end-to-end and populate the review
console (see [SETUP.md](SETUP.md)).

---

# Part 3 — Local ↔ production mapping

The fourth design principle is "same shape as production." Every local component
has a named AWS counterpart, so the POC exercises the real architecture rather
than a toy:

| POC (local)                              | Production                                               |
| ---------------------------------------- | -------------------------------------------------------- |
| Ingress simulator CLI → S3 + EventBridge | SES inbound receipt rule → S3 + EventBridge              |
| Durable-execution testing SDK runner     | Lambda Durable Functions                                 |
| DynamoDB Local (LocalStack)              | DynamoDB                                                 |
| JSONL gamelan event logs                 | DynamoDB/S3-backed event store                           |
| Local vector store + Titan embeddings    | Bedrock Knowledge Bases                                  |
| FastAPI review app (localhost, no auth)  | Agent-assist console (ALB + Lambda/ECS, SSO)             |
| LocalStack SES send                      | SES outbound (+ suppression list, DKIM, bounce handling) |
| Bedrock (dev account, on-demand)         | Bedrock (prod account, provisioned throughput)           |
| Jaeger via docker-compose                | ADOT → CloudWatch / X-Ray                                |

Consciously out of scope for the POC: authn/authz on the review console, email
threading across replies, bounce/complaint handling, rate limiting,
multi-reviewer assignment, and data-retention policies.

One honesty note carried in the design docs: the case's customer identity derives
from the unauthenticated `From` header, so a spoofed sender could still read
another customer's orders — DKIM/SES sender authentication is the production
mitigation. This is distinct from, and does not weaken, the LLM-side injection
firewall, which prevents the _model_ from ever choosing whose data to read.

---

# Part 4 — Map of the repository

Every package under `src/csagent/`, with its one-line responsibility:

| Package          | Responsibility                                                                                                                                   |
| ---------------- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| `models.py`      | Every cross-boundary pydantic model (shapes only, no logic).                                                                                     |
| `config.py`      | Env-overridable settings; `aws_client` (LocalStack) vs `bedrock_client` (real).                                                                  |
| `deps.py`        | Dependency container: config + stores + retriever.                                                                                               |
| `bootstrap.py`   | Idempotently create LocalStack tables/buckets/event bus.                                                                                         |
| `ingress/`       | Simulate an inbound email (S3 + EventBridge) and parse it.                                                                                       |
| `workflow/`      | The lifecycle: `orchestrator` (plain step functions + sync pipeline), `durable` (the durable-execution wrapper), `ingestion` (idempotent entry). |
| `agent/`         | One gamelan turn: `session` (the loop), `tools` (read-only lookups), `instructions` (system prompt), `citations` (grounding).                    |
| `guardrails/`    | The five layers: `triage`, `tool_args`, `pii`, `output_rules`, `judge`, aggregated by `report`.                                                  |
| `retrieval/`     | The knowledge base: `build`, `chunker`, `embedder`, `store`.                                                                                     |
| `stores/`        | DynamoDB-backed persistence (`dynamo`) and fixture seeding (`fixtures`).                                                                         |
| `egress/`        | Send the approved reply via SES and archive it to S3.                                                                                            |
| `observability/` | OTel tracing and JSONL metrics.                                                                                                                  |
| `review_ui/`     | The FastAPI reviewer console: `app` (routes), `presenters` (pure display logic), templates.                                                      |

Supporting directories: `corpus/` (the authored KB), `fixtures/` (seed
customers/orders and sample emails), `scripts/` (the smoke-seed and crash demo),
`tests/`, `evals/`, and `docs/`.

---

# Where to start reading

If you want to read the code rather than the prose, a good path that mirrors this
tour:

1. **`src/csagent/models.py`** — meet the data. Everything else moves these
   shapes around.
2. **`src/csagent/workflow/orchestrator.py`** — `process_inbound` and
   `process_decision` are the whole lifecycle in plain functions, the clearest
   single view of the pipeline.
3. **`src/csagent/agent/session.py`** — `run_agent_turn`, where cognition and
   guardrails come together.
4. **`src/csagent/guardrails/`** — read `report.py` first (how checks aggregate),
   then the individual layers.
5. **`src/csagent/workflow/durable.py`** — how the same steps become a
   crash-recoverable execution, and how the review UI resumes it.

From there, `retrieval/`, `stores/`, `egress/`, and `observability/` fill in the
cross-cutting details.
