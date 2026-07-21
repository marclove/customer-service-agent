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


@pytest.mark.bedrock
def test_converse_live_roundtrip():
    out = converse("Reply with exactly the word: pong")
    assert "pong" in out.lower()
