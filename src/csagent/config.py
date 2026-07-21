import os
from dataclasses import dataclass, field


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


@dataclass
class Config:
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
    """LiteLLM model string for the configured chat provider (I0/provider-switch).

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
    import boto3

    cfg = cfg or Config()
    return boto3.client("bedrock-runtime", region_name=cfg.bedrock_region)
