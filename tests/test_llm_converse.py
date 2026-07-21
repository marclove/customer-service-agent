from unittest.mock import MagicMock, patch

import pytest

from csagent.llm import _parse_json_reply, converse

pytestmark_live = pytest.mark.bedrock


def test_parse_json_reply_plain():
    assert _parse_json_reply('{"a": 1}') == {"a": 1}


def test_parse_json_reply_fenced():
    assert _parse_json_reply('```json\n{"a": 1}\n```') == {"a": 1}


def test_parse_json_reply_with_prose_raises():
    with pytest.raises(ValueError):
        _parse_json_reply("Sure! Here you go")


def test_parse_json_reply_bare_list_raises():
    with pytest.raises(ValueError):
        _parse_json_reply("[1, 2, 3]")


def test_parse_json_reply_bare_string_raises():
    with pytest.raises(ValueError):
        _parse_json_reply('"just a string"')


@pytest.mark.bedrock
def test_converse_live_roundtrip():
    out = converse("Reply with exactly the word: pong")
    assert "pong" in out.lower()


def test_converse_uses_litellm_and_extracts_text():
    fake = MagicMock()
    fake.choices = [MagicMock()]
    fake.choices[0].message.content = "pong"
    with patch("csagent.llm.litellm.completion", return_value=fake) as comp:
        from csagent.llm import converse
        out = converse("say pong", system="be terse")
    assert out == "pong"
    # routed through chat_model; provider default is anthropic
    kwargs = comp.call_args.kwargs
    assert kwargs["model"].startswith("anthropic/")
    # system + user messages both passed
    roles = [m["role"] for m in kwargs["messages"]]
    assert roles == ["system", "user"]
    assert kwargs["temperature"] == 0.0 and kwargs["drop_params"] is True
