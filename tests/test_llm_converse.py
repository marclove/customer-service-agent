from unittest.mock import MagicMock, patch

import pytest

from csagent.llm import _parse_json_reply, converse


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


def test_parse_json_reply_fenced_with_trailing_prose():
    # Real Anthropic replies sometimes fence the JSON and then explain it in
    # prose. The closing ``` is no longer at end-of-string, so outer-fence
    # stripping alone leaves invalid JSON — we must extract the embedded object.
    reply = (
        '```json\n{\n  "score": 0,\n  "unsupported_claims": ["the 30-day claim"]\n}\n```\n\n'
        'The draft asserts a delivery-based window the evidence does not support.'
    )
    assert _parse_json_reply(reply) == {"score": 0, "unsupported_claims": ["the 30-day claim"]}


def test_parse_json_reply_prose_before_object():
    assert _parse_json_reply('Here is my verdict: {"score": 1, "issues": []}') == {
        "score": 1,
        "issues": [],
    }


def test_parse_json_reply_object_with_nested_braces_and_string_braces():
    reply = '{"score": 1, "note": "contains a } brace", "meta": {"ok": true}} trailing junk'
    assert _parse_json_reply(reply) == {
        "score": 1,
        "note": "contains a } brace",
        "meta": {"ok": True},
    }


@pytest.mark.live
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


from types import SimpleNamespace

from csagent.llm import collect_usage


def _fake_completion(content="pong", usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20)):
    fake = MagicMock()
    fake.choices = [MagicMock()]
    fake.choices[0].message.content = content
    fake.usage = usage
    return fake


def test_converse_records_usage_when_collecting():
    with patch("csagent.llm.litellm.completion", return_value=_fake_completion()):
        with collect_usage() as collected:
            converse("say pong", component="judge")
            converse("say pong again", component="judge")
            converse("classify", component="triage")
    assert collected["judge"].input_tokens == 200
    assert collected["judge"].output_tokens == 40
    assert collected["triage"].total == 120


def test_converse_without_collector_is_noop():
    with patch("csagent.llm.litellm.completion", return_value=_fake_completion()):
        assert converse("say pong") == "pong"


def test_converse_missing_usage_records_nothing():
    with patch("csagent.llm.litellm.completion", return_value=_fake_completion(usage=None)):
        with collect_usage() as collected:
            converse("say pong", component="judge")
    assert collected == {}


def test_collector_resets_after_exit():
    with patch("csagent.llm.litellm.completion", return_value=_fake_completion()):
        with collect_usage() as first:
            converse("a", component="judge")
        converse("b", component="judge")  # outside — must not land in `first`
    assert first["judge"].input_tokens == 100
