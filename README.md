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
- **Layered guardrails.** Triage, a tool-level injection firewall, PII
  redaction, deterministic output rules, and LLM-as-judge checks — they *flag*
  for the reviewer, they don't silently suppress.
- **Durable by design.** Each case is one durable execution; a crash mid-case
  resumes from its event log with no email lost or double-sent.
- **Human-in-the-loop console.** A FastAPI review UI showing each draft's
  sources, guardrail report, and risk flags.
- **Production-shaped, run locally.** LocalStack stands in for S3, DynamoDB,
  EventBridge, and SES; every local component has a named AWS counterpart.
- **One trace per case.** End-to-end OpenTelemetry tracing spans ingest → agent
  → the human-review wait → send.

## Tech at a glance

| Concern | Choice |
|---------|--------|
| Agent framework | gamelan (event-sourced sessions, checks on connections) |
| Chat model | Claude via the Anthropic API (Amazon Bedrock also supported) |
| Embeddings | Amazon Bedrock Titan + a local vector store |
| Workflow | AWS durable-execution SDK (run locally via its testing SDK) |
| Simulated AWS | LocalStack — S3, DynamoDB, EventBridge, SES |
| Review UI | FastAPI + Jinja |
| Observability | OpenTelemetry → Jaeger |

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
