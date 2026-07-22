"""Test doubles and event helpers shared across the suite."""

import json


def text_part(text: str) -> dict:
    return {"kind": "text", "text": text}


def tool_call_part(call_id: str, name: str, args: dict) -> dict:
    # Verified against the installed gamelan (v0.0.10) in Task 4 Step 2:
    # gamelan.providers.anthropic._build_tool_use and
    # gamelan/tests/test_stdlib.py::assistant_tool_call. Gamelan's
    # LlmResponse does NOT carry tool calls inside `parts` — it carries
    # them in a sibling `tool_calls` list, each entry shaped
    # {"id": ..., "name": ..., "arguments": <JSON-encoded string>}.
    # This helper keeps the brief's ergonomic "one dict per script part"
    # shape; ScriptedLlmSource.dispatch below splits `text` vs `tool_call`
    # kinds into gamelan's real `parts` / `tool_calls` wire fields.
    return {
        "kind": "tool_call",
        "id": call_id,
        "name": name,
        "arguments": json.dumps(args),
    }


class ScriptedLlmSource:
    """LLM stand-in: returns the next scripted assistant message per dispatch.

    script: list of `parts` lists — one entry per expected LlmRequest.
    Each parts list may mix `text_part(...)` and `tool_call_part(...)`
    entries. `dispatch` reshapes them into gamelan's real wire format:
    text-kind entries go into `parts`, tool_call-kind entries go into a
    sibling `tool_calls` list (gamelan.providers.anthropic /
    gamelan stdlib "messages" transducer contract — Task 4 Step 2).
    """

    def __init__(self, script: list[list[dict]], input_tokens: int = 0,
                 output_tokens: int = 0):
        self._script = list(script)
        self._input_tokens = input_tokens
        self._output_tokens = output_tokens
        self.requests: list[dict] = []  # captured for assertions

    def interface(self) -> list[dict]:
        return [{"request_type": "LlmRequest", "result_type": "LlmResponse"}]

    async def dispatch(self, request_tag: str, request_data: dict) -> tuple[str, dict]:
        self.requests.append(request_data)
        parts = self._script.pop(0)

        text_parts = [p for p in parts if p.get("kind") == "text"]
        tool_calls = [
            {"id": p["id"], "name": p["name"], "arguments": p["arguments"]}
            for p in parts
            if p.get("kind") == "tool_call"
        ]

        response: dict = {
            "role": "assistant",
            "parts": text_parts,
            "input_tokens": self._input_tokens,
            "output_tokens": self._output_tokens,
        }
        if tool_calls:
            response["tool_calls"] = tool_calls

        return ("LlmResponse", response)


class ItemizedScriptedLlmSource:
    """Scripted LLM double that mimics real providers' item-level event
    stream: each dispatch yields ("LlmContent", {...}) then a terminating
    ("LlmResponse", {...}) carrying usage — unlike ScriptedLlmSource's single
    monolithic tuple. Use it to exercise the list-dispatch path (PII
    redaction of LlmContent, the OTel usage-merge workaround, replay of
    enriched logs). `script` is one assistant text per expected LlmRequest."""

    def __init__(self, script: list[str], input_tokens: int = 100,
                 output_tokens: int = 25):
        self._script = list(script)
        self._input_tokens = input_tokens
        self._output_tokens = output_tokens

    def interface(self) -> list[dict]:
        return [{"request_type": "LlmRequest", "result_type": "LlmResponse"}]

    async def dispatch(self, request_tag: str, request_data: dict, stream=None):
        text = self._script.pop(0)
        yield ("LlmContent", {"content": {"type": "text", "text": text}})
        yield ("LlmResponse", {
            "role": "assistant", "parts": [], "tool_calls": [],
            "input_tokens": self._input_tokens,
            "output_tokens": self._output_tokens,
            "stop_reason": "end_turn",
        })
