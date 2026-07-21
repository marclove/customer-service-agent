from csagent.config import Config, aws_client


def test_config_defaults():
    cfg = Config()
    assert cfg.aws_endpoint_url == "http://localhost:4566"
    assert cfg.inbound_bucket == "cs-inbound-emails"
    assert cfg.event_bus == "cs-events"


def test_config_env_override(monkeypatch):
    monkeypatch.setenv("BEDROCK_MODEL_ID", "override-model")
    assert Config().bedrock_model_id == "override-model"


def test_aws_client_points_at_localstack():
    client = aws_client("s3")
    assert client.meta.endpoint_url == "http://localhost:4566"
