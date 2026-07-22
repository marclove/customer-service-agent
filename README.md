> [!NOTE]
> I built this over about two days as a hands-on demonstration of how I take an
> applied-AI product from a blank repository to a running, reviewed, and
> observable system. The agent drafts customer-service email replies — but the
> point of the project is everything _around_ the model: durable execution,
> retrieval grounding, layered guardrails, evaluations, and a cloud-native AWS
> architecture. I moved quickly by leaning heavily on generative-AI coding tools,
> while keeping the work disciplined with test-driven development, per-change code
> review, and gold-set evals — so speed didn't come at the cost of rigor or my own
> understanding of the system.
>
> **What it's meant to demonstrate:**
>
> - **Agentic systems built for production realities** — one durable execution per
>   case (crash-safe; no email lost or double-sent), grounded drafts with
>   traceable citations, and a single OpenTelemetry trace per case from ingest
>   through the human-review wait to send.
> - **Applied AI, done safely** — defense-in-depth guardrails (triage, a fixed
>   set of tools locked to the current customer, PII redaction, deterministic
>   rules, and LLM-as-judge) plus a gold-set eval harness — targeting
>   hallucination and misuse directly rather than hoping the model behaves.
> - **Cloud-native, event-driven AWS architecture** — S3 + EventBridge ingestion,
>   DynamoDB, SES, and an AWS durable-execution workflow, each mapped to a named
>   production counterpart and developed locally against LocalStack.
> - **Rapid prototyping; AI-assisted zero-to-one delivery** — from empty repo to
>   this system in ~2 days by using AI coding tools effectively, without giving
>   up architectural control.
> - **Engineering discipline** — test-driven development, small well-reviewed
>   commits with a clean Git history, typed data contracts at every boundary, and
>   focused modules that are easy to reason about.
>
> The [architecture tour](docs/ARCHITECTURE.md) is the best place to see the design
> thinking; the [PRD](docs/PRD.md) shows how I scoped and specified it up front.

---

# Aurelia Home — Customer Service Agent

An LLM-powered customer-service email agent that drafts **grounded,
policy-compliant** replies and routes every one to a **human reviewer** before
anything is sent. It's a local-first proof of concept for a fictional home-goods
retailer, "Aurelia Home," built to mirror the architectural shape of a
production AWS system rather than to be a throwaway demo.

The guiding idea: the agent drafts, the human decides. The system's job is to
make reviewers faster and drafts safer — not to remove them.

## What it does

A customer email comes in; the agent looks up the real order or the relevant
policy, drafts a cited reply, runs it through layered guardrails, and places it
in a review queue. A human approves, edits, or rejects it (a rejection sends the
agent back to redraft with notes). Approved replies are sent and archived with a
full decision trail.

```
email → ingest → agent draft (grounded, cited) → guardrails
      → human review → approve/edit → send + archive
                     ↘ reject → redraft   ↘ triage → manual
```

## Highlights

- **Every claim is grounded.** Drafts cite the knowledge-base passage or order
  lookup behind each statement; hallucinated citations are dropped and flagged.
- **Layered guardrails.** Triage, a fixed set of tools locked to the current
  customer, PII redaction, deterministic output rules, and LLM-as-judge
  checks — they _flag_ for the reviewer, they don't silently suppress.
- **Durable by design.** Each case is one durable execution; a crash mid-case
  resumes from its event log with no email lost or double-sent.
- **Human-in-the-loop console.** A FastAPI review UI showing each draft's
  sources, guardrail report, and risk flags.
- **Production-shaped, run locally.** LocalStack stands in for S3, DynamoDB,
  EventBridge, and SES; every local component has a named AWS counterpart.
- **One trace per case.** End-to-end OpenTelemetry tracing spans ingest → agent
  → the human-review wait → send.

## The review console

Every draft lands here, never in a customer's inbox. The reviewer works a queue
where each row surfaces the draft's risk level, how many guardrails passed or
failed, the specific flags that fired (tone, groundedness, missing citations),
and the triage verdict — so the riskiest drafts are obvious at a glance before
anyone opens them.

![The Aurelia Home review console: a queue of drafts pending human review, each row showing risk level, guardrail pass/fail counts, flags, and triage category.](docs/images/review-console.png)

Opening a case shows the customer's email, the drafted reply, each claim traced
to its source, the full guardrail report, and approve / edit / reject controls.

![The Aurelia Home case-detail view: a refund inquiry with the customer's email, the drafted reply, its citations (one order-lookup tool source and one knowledge-base source), a guardrail report where groundedness and tone are flagged while the deterministic checks pass, the tool trace, and the approve/edit/reject decision form.](docs/images/case-detail.png)

This is where "the agent drafts, the human decides" becomes concrete. Every claim
in the draft links to the order lookup or knowledge-base passage behind it, and
the guardrail report calls out the exact sentence the groundedness judge wasn't
satisfied with — so the reviewer is correcting a specific, evidenced concern, not
eyeballing raw model output. See the
[architecture tour](docs/ARCHITECTURE.md#5-the-review-queue) for how the queue,
case detail, and history views fit together.

## Tech at a glance

| Concern         | Choice                                                       |
| --------------- | ------------------------------------------------------------ |
| Agent framework | gamelan (event-sourced sessions, checks on connections)      |
| Chat model      | Claude via the Anthropic API (Amazon Bedrock also supported) |
| Embeddings      | Amazon Bedrock Titan + a local vector store                  |
| Workflow        | AWS durable-execution SDK (run locally via its testing SDK)  |
| Simulated AWS   | LocalStack — S3, DynamoDB, EventBridge, SES                  |
| Review UI       | FastAPI + Jinja                                              |
| Observability   | OpenTelemetry → Jaeger                                       |

## Quick start

Getting from a fresh clone to a running review console with seed data takes
about 15–20 minutes. The full, step-by-step walkthrough — prerequisites,
credentials, and each command — is in the **[setup guide](docs/SETUP.md)**.

In brief, once prerequisites are in place:

```sh
mise install                      # toolchain (Python, uv, Rust)
uv sync --all-extras              # dependencies (the durable extra is required)
source .venv/bin/activate
docker compose up -d localstack   # simulated AWS
python -m csagent.bootstrap       # create tables/buckets/bus
python -m csagent.stores.fixtures # seed customers + orders
python -m csagent.retrieval.build # build the knowledge base
python -m scripts.seed_review_queue --reset   # populate the queue
uvicorn csagent.review_ui.app:app # → http://localhost:8000
```

## Documentation

- **[Setup guide](docs/SETUP.md)** — get the project running locally, from a
  fresh clone to a live review console with seed data.
- **[Architecture tour](docs/ARCHITECTURE.md)** — a guided, end-to-end walk
  through the codebase, following one request and explaining the design
  decisions along the way.
- **[Product requirements (PRD)](docs/PRD.md)** — the product rationale, feature
  definitions (F1–F12), workflow and agent specs, guardrails, target metrics,
  and the gold-set eval plan.
- **[Original project brief](docs/prompts/request-for-prd.md)** — the prompt
  that kicked off the project and produced the PRD.
