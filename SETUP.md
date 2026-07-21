# Setup Guide — Aurelia Home Customer Service Agent

This guide takes you from a freshly cloned repository to a running **review
console** populated with realistic seed data. It's written for engineers who are
new to the project, so it starts with the essentials and explains what each step
is doing.

By the end you'll have:

- the Python toolchain and dependencies installed,
- a local, simulated AWS environment (LocalStack) with all resources and fixture
  data in place,
- a built knowledge base,
- a review queue seeded by running real customer emails through the full agent
  pipeline, and
- the review console running in your browser.

Plan on ~15–20 minutes the first time.

---

## What is the review console?

The review console is the **human-in-the-loop control point** of the system. The
agent drafts replies to customer emails; a human reviewer decides what actually
gets sent. Nothing goes out without an explicit human approval — guardrails
*flag* risky drafts, they never silently send or suppress.

It has three views:

- **Queue** (`/`) — every AI-drafted reply awaiting a decision, with a per-item
  risk badge, guardrail summary, flags, and triage classification.
- **Case detail** (`/case/{id}`) — the customer's email, the draft, the sources
  each claim is grounded in (KB passage vs. tool result), the guardrail report,
  and the decision form (approve / edit & approve / reject with notes).
- **History** (`/history`) — an audit trail of closed cases, including what was
  actually sent.

The whole point of the setup below is to get this console running against real,
end-to-end data so you can see the system work.

---

## Prerequisites

Before you start, make sure you have:

| Requirement | Why you need it |
|-------------|-----------------|
| **Docker** (Desktop or an equivalent like Colima), running | Runs LocalStack, the simulated AWS stack (S3, DynamoDB, EventBridge, SES). |
| **[mise](https://mise.jdx.dev/)** | Installs and pins the Python / uv / Rust toolchain this repo expects. |
| **An Anthropic API key** | The agent's chat model runs against the Anthropic API. |
| **AWS credentials with Amazon Bedrock Titan embeddings access** (region `us-east-1`) | Text embeddings for the knowledge base **always** go through real Bedrock Titan — even though chat goes through Anthropic. Without this, building the KB and running the agent pipeline will fail. |

> **Why two different credentials?** Chat and embeddings use different
> providers. The chat model is served by the Anthropic API (`ANTHROPIC_API_KEY`);
> the embedding model (`amazon.titan-embed-text-v2:0`) is served by real AWS
> Bedrock and uses your standard AWS credential chain. LocalStack (S3/DynamoDB/
> EventBridge/SES) needs **no** real credentials — the code supplies dummy ones
> automatically.

---

## 1. Install the toolchain

From the repository root:

```sh
mise install
```

This installs the exact versions pinned in `mise.toml` — Python 3.11.15, uv, and
Rust.

## 2. Install dependencies

Use uv to create the virtual environment and install everything, including the
optional extras:

```sh
uv sync --all-extras
```

> **`--all-extras` is required, not optional.** It installs two extra dependency
> groups: `dev` (pytest, for the test suite) and `durable` (the AWS durable
> execution SDK). The review console imports the durable-workflow layer at
> startup, so **without the `durable` extra the server will fail to launch** with
> an `ImportError`.

Activate the environment (every later command assumes it's active):

```sh
source .venv/bin/activate
```

## 3. Configure credentials

Set your Anthropic API key:

```sh
export ANTHROPIC_API_KEY="sk-ant-..."
```

Configure AWS credentials for Bedrock Titan embeddings. Any standard method
works — `aws configure`, environment variables, or SSO. For example:

```sh
export AWS_ACCESS_KEY_ID="..."
export AWS_SECRET_ACCESS_KEY="..."
# Optionally, if you use temporary credentials:
# export AWS_SESSION_TOKEN="..."
```

Make sure the account/role has **Bedrock model access to
`amazon.titan-embed-text-v2:0` in `us-east-1`**. (You can change the region with
`BEDROCK_REGION` and the model with `EMBED_MODEL_ID` if needed.)

> **Tip:** put these `export`s in a local, git-ignored file (e.g. `.env.local`)
> and `source` it, so you don't retype them each session.

## 4. Start LocalStack

Bring up the simulated AWS environment:

```sh
docker compose up -d localstack
```

Confirm it's healthy (this should return JSON, not a connection error):

```sh
curl -s http://localhost:4566/_localstack/health
```

> The `docker-compose.yml` also defines an optional **Jaeger** service for
> distributed tracing. You don't need it for normal use; start it with
> `docker compose up -d jaeger` and set `CSAGENT_TRACING=1` only if you want to
> inspect traces (its UI is at http://localhost:16686).

## 5. Create AWS resources and seed base data

Create the DynamoDB tables, S3 buckets, and EventBridge bus in LocalStack:

```sh
python -m csagent.bootstrap
# -> "LocalStack resources ready"
```

Load the fixture customers and orders (the catalog of accounts and purchases the
agent looks up to ground its replies):

```sh
python -m csagent.stores.fixtures
# -> "seeded customers and orders"
```

## 6. Build the knowledge base

Chunk and embed the authored support documents in `corpus/` (returns policy,
shipping methods, damaged-items handling, etc.) into the local vector store. This
is what lets the agent cite policy passages when it drafts:

```sh
python -m csagent.retrieval.build
# -> "indexed N chunks into ./data/kb.sqlite3"
```

> This step calls **real Bedrock Titan** to embed each chunk, so it requires the
> AWS credentials from step 3. If you see a credentials or access-denied error
> here, revisit that step.

## 7. Seed the review queue (full-stack smoke check)

Run a curated set of ~8 customer emails through the **real** agent pipeline and
populate the review queue:

```sh
python -m scripts.seed_review_queue --reset
```

This is both a data seeder and an **end-to-end smoke check of your local setup**.
Each email is sent through ingest → agent draft → guardrails → review queue,
exactly as a real one would be. It exercises every distinguishing behavior:
grounded status replies, policy-constrained answers, triage of a prompt-injection
attempt, and a cross-customer data-access block.

Each scenario declares its expected outcome, and the script prints an
expected-vs-actual summary ending in a tally like `7/8 as expected`. A mismatch
or error is your signal that some part of the local stack is misconfigured — it
exits non-zero if any email actually errored.

- `--reset` clears the queue first, so re-running gives a clean ~8-item queue
  instead of piling up. Omit it to add on top of what's already there.
- This step uses **both** credentials: the Anthropic API for drafting and Bedrock
  Titan for the retrieval embeddings.

> **Note:** this seed is a developer smoke-check tool. It is **not** the mechanism
> for loading genuine data for subject-matter-expert review — that's a separate
> effort.

## 8. Launch the review console

Start the web server:

```sh
uvicorn csagent.review_ui.app:app
```

Open **http://localhost:8000** in your browser. You should land on the pending-
review queue, populated with the drafts from step 7. Click a case to see the
draft, its grounding, and the guardrail report, and to approve, edit, or reject
it.

- To make it reachable from another device (e.g. for a demo), add
  `--host 0.0.0.0 --port 8000`.
- Browsing the queue, case details, and history only reads from LocalStack — no
  Anthropic/AWS calls. **Rejecting** a draft, however, sends the agent back to
  redraft, which runs the pipeline again (and therefore uses the Anthropic +
  Bedrock credentials).

That's the full loop: an email arrives, the agent drafts a grounded reply,
guardrails vet it, and you review and decide.

---

## Running the tests (optional)

The test suite requires LocalStack to be running (step 4):

```sh
pytest
```

Tests that call a real LLM provider are tagged `live` and are **deselected by
default**, so the standard run makes no billable API calls. Tests that touch
LocalStack are tagged `localstack`; to run only the pure, no-infrastructure tests:

```sh
pytest -m "not localstack"
```

---

## Troubleshooting

| Symptom | Likely cause / fix |
|---------|--------------------|
| `ImportError` when launching the review console | The `durable` extra isn't installed. Re-run `uv sync --all-extras` (step 2). |
| Connection error to `localhost:4566` | LocalStack isn't running. `docker compose up -d localstack` and confirm Docker itself is running. |
| Credentials / `AccessDenied` / 404 error during `retrieval.build` or the seed | Missing or under-privileged AWS credentials for Bedrock Titan embeddings. See step 3; verify Bedrock model access in your region. |
| `ANTHROPIC_API_KEY` errors while seeding | The key isn't exported in the current shell. Re-run the `export` from step 3. |
| `ResourceNotFoundException` on a DynamoDB table | You skipped `python -m csagent.bootstrap` (step 5), or LocalStack was restarted and lost state — re-run bootstrap and the fixture/KB/seed steps. |
| Port 8000 already in use | Launch on another port: `uvicorn csagent.review_ui.app:app --port 8001`. |
| Queue is empty after launching | Re-run the seed (step 7); confirm it reported cases as `draft`. |

> LocalStack in this compose file does not persist across `docker compose down`.
> If you tear it down, re-run steps 5–7 to recreate resources, fixtures, the KB,
> and the queue.

---

## Optional: AI-assisted development with AWS tooling

These steps are unrelated to running the app — they set up AWS tooling for use
with an AI coding assistant, and are entirely optional.

**AWS MCP server.** Two options:

- The [AWS MCP server](https://docs.aws.amazon.com/agent-toolkit/latest/userguide/getting-started-aws-mcp-server.html),
  which enables browsing the official docs and taking AWS console actions on your
  behalf through the API. If you choose this path, ensure you're appropriately
  limiting IAM permissions.
- The [AWS Knowledge MCP server](https://awslabs.github.io/mcp/servers/aws-knowledge-mcp-server),
  which only enables browsing the official docs.

The linked setup docs don't mention it, but it's smart to scope the MCP server to
this particular project:

```sh
claude mcp add aws-mcp https://aws-mcp.us-east-1.api.aws/mcp --transport http --scope local
```

This enables the MCP server for you (not others who clone the repo) and scopes it
to this project.

**AWS skills.** [Install AWS skills](https://docs.aws.amazon.com/agent-toolkit/latest/userguide/aws-cli.html)
via the AWS CLI:

```sh
aws configure agent-toolkit
```
