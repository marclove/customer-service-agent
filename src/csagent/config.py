"""Central runtime configuration for csagent: LocalStack endpoints, table/bucket
names, and the LLM/embedding provider settings shared by every package
(ingress, workflow, agent, guardrails, retrieval, stores, egress, observability,
review_ui). Every field is overridable via environment variable so the same
code runs in tests, the eval harness, and the interactive demo without edits."""

import os
from dataclasses import dataclass, field


def _env(name: str, default: str) -> str:
    """Read an env var with a default, isolating os.environ access so Config's
    field factories stay one-liners."""
    return os.environ.get(name, default)


@dataclass
class Config:
    """All tunable settings for a csagent run: LocalStack endpoint/region, the
    chat LLM provider + model ids (Anthropic direct vs Bedrock), the Bedrock
    embedding model, and the on-disk/S3/DynamoDB/EventBridge resource names
    used throughout the simulated-AWS stack. A bare ``Config()`` reads current
    env vars, so constructing it fresh per call (rather than caching a
    singleton) is deliberate and cheap."""

    aws_endpoint_url: str = field(default_factory=lambda: _env("AWS_ENDPOINT_URL", "http://localhost:4566"))
    aws_region: str = "us-east-1"
    bedrock_region: str = field(default_factory=lambda: _env("BEDROCK_REGION", "us-east-1"))
    bedrock_model_id: str = field(
        default_factory=lambda: _env("BEDROCK_MODEL_ID", "us.anthropic.claude-sonnet-4-5-20250929-v1:0")
    )
    embed_model_id: str = field(default_factory=lambda: _env("EMBED_MODEL_ID", "amazon.titan-embed-text-v2:0"))
    llm_provider: str = field(default_factory=lambda: _env("LLM_PROVIDER", "anthropic"))
    anthropic_model_id: str = field(
        default_factory=lambda: _env("ANTHROPIC_MODEL_ID", "claude-sonnet-4-5")
    )
    sessions_dir: str = "./sessions"
    vector_db_path: str = "./data/kb.sqlite3"
    metrics_path: str = "./data/metrics.jsonl"
    corpus_dir: str = "./corpus"
    inbound_bucket: str = "cs-inbound-emails"
    outbound_bucket: str = "cs-outbound-archive"
    event_bus: str = "cs-events"
    support_addr: str = "support@aureliahome.example"
    processed_messages_table: str = "cs-processed-messages"
    durable_dir: str = "./data/durable"


def chat_model(cfg: Config | None = None) -> str:
    """LiteLLM model string for the configured chat provider.

    'anthropic' -> the direct Anthropic Messages API (needs ANTHROPIC_API_KEY);
    'bedrock'   -> Amazon Bedrock (needs AWS creds + model access). Embeddings do
    NOT go through this — they always use Bedrock Titan via bedrock_client()."""
    cfg = cfg or Config()
    if cfg.llm_provider == "anthropic":
        return f"anthropic/{cfg.anthropic_model_id}"
    if cfg.llm_provider == "bedrock":
        return f"bedrock/{cfg.bedrock_model_id}"
    raise ValueError(f"unknown llm_provider: {cfg.llm_provider!r}")


def aws_client(service: str, cfg: Config | None = None):
    """boto3 client pointed at LocalStack, not real AWS: fixed dummy
    credentials and ``cfg.aws_endpoint_url`` are enough since LocalStack
    doesn't check them. Used for S3, DynamoDB, EventBridge, and SES — every
    simulated-AWS resource except Bedrock, which needs the real endpoint."""
    import boto3

    cfg = cfg or Config()
    return boto3.client(
        service,
        region_name=cfg.aws_region,
        endpoint_url=cfg.aws_endpoint_url,
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )


def bedrock_client(cfg: Config | None = None):
    """boto3 client for the real Bedrock runtime (region only, no LocalStack
    endpoint override) — used for Titan embeddings, which always go through
    Bedrock regardless of ``llm_provider``."""
    import boto3

    cfg = cfg or Config()
    return boto3.client("bedrock-runtime", region_name=cfg.bedrock_region)
