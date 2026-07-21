import pytest

from csagent.config import Config, chat_model


def test_anthropic_provider_string():
    cfg = Config(llm_provider="anthropic", anthropic_model_id="claude-sonnet-4-5")
    assert chat_model(cfg) == "anthropic/claude-sonnet-4-5"


def test_bedrock_provider_string():
    cfg = Config(llm_provider="bedrock", bedrock_model_id="us.anthropic.claude-x")
    assert chat_model(cfg) == "bedrock/us.anthropic.claude-x"


def test_default_provider_is_anthropic():
    # Default config routes to the direct Anthropic API.
    assert chat_model(Config()).startswith("anthropic/")


def test_unknown_provider_raises():
    with pytest.raises(ValueError):
        chat_model(Config(llm_provider="oracle"))


def test_env_overrides(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "bedrock")
    monkeypatch.setenv("ANTHROPIC_MODEL_ID", "claude-sonnet-5")
    cfg = Config()
    assert cfg.llm_provider == "bedrock"
    assert cfg.anthropic_model_id == "claude-sonnet-5"
