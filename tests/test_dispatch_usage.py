"""make_dispatch copies the final LlmResponse's token counts onto the first
event of a multi-event LLM dispatch — the gamelan-0.0.10 workaround that lets
its OTel hook (which only sees response[0]) emit gen_ai.usage.* attributes."""
from csagent.agent.session import make_dispatch
from tests.support import ItemizedScriptedLlmSource


class _Conn:
    def __init__(self, source):
        self.source = source


class _Router:
    def __init__(self, source):
        self._conn = _Conn(source)

    def resolve(self, request_type):
        return self._conn


class _NoTools:
    async def discover(self):
        return []


async def test_first_event_enriched_with_final_usage():
    source = ItemizedScriptedLlmSource(["Hello there."], input_tokens=111, output_tokens=22)
    dispatch = make_dispatch(_Router(source), _NoTools())
    out = await dispatch("LlmRequest", {"context": []})
    assert [tag for tag, _ in out] == ["LlmContent", "LlmResponse"]
    assert out[0][1]["input_tokens"] == 111
    assert out[0][1]["output_tokens"] == 22
    assert out[0][1]["content"]["text"] == "Hello there."   # payload untouched
    assert out[1][1]["input_tokens"] == 111                  # final event unchanged
