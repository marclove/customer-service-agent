"""Thin LiteLLM wrapper shared by everything that needs a bare chat completion
outside of a gamelan agent session: the triage classifier, the LLM judge
(F12), and any other one-shot prompt. The agent's own draft/tool-calling loop
goes through gamelan's LLM source, not this module."""

import json
import re
from contextlib import contextmanager
from contextvars import ContextVar

import litellm

from csagent.config import Config, chat_model
from csagent.models import TokenUsage


_usage_collector: ContextVar[dict[str, TokenUsage] | None] = ContextVar(
    "usage_collector", default=None
)


@contextmanager
def collect_usage():
    """Install an ambient per-component token-usage collector for the duration
    of the block. Every ``converse``/``converse_json`` call inside it (same
    task/context — contextvars propagate through awaits) adds its litellm
    ``resp.usage`` counts under its ``component`` key. Yields the dict so the
    caller reads accumulated ``TokenUsage`` entries after the block; when no
    collector is installed, recording is a silent no-op."""
    collected: dict[str, TokenUsage] = {}
    token = _usage_collector.set(collected)
    try:
        yield collected
    finally:
        _usage_collector.reset(token)


def _record_usage(component: str, resp) -> None:
    """Add ``resp.usage`` to the active collector (no-op without one, or when
    the response carries no usage — some doubles/providers omit it)."""
    collector = _usage_collector.get()
    if collector is None:
        return
    usage = getattr(resp, "usage", None)
    if usage is None:
        return
    entry = collector.setdefault(component, TokenUsage())
    entry.input_tokens += int(getattr(usage, "prompt_tokens", 0) or 0)
    entry.output_tokens += int(getattr(usage, "completion_tokens", 0) or 0)


def converse(prompt: str, system: str | None = None, cfg: Config | None = None,
             component: str = "other") -> str:
    """One-shot chat completion for judges/triage, via the configured provider.

    Routed through LiteLLM (chat_model): 'anthropic/…' hits the direct Anthropic
    API, 'bedrock/…' hits Bedrock. drop_params=True lets a newer model that
    rejects temperature just work (temperature=0.0 is valid on Sonnet 4.5).
    When a token-usage collector is active, records token counts under the
    given component."""
    cfg = cfg or Config()
    messages = ([{"role": "system", "content": system}] if system else []) + [
        {"role": "user", "content": prompt}
    ]
    resp = litellm.completion(
        model=chat_model(cfg), messages=messages,
        max_tokens=1024, temperature=0.0, drop_params=True,
    )
    _record_usage(component, resp)
    return resp.choices[0].message.content


def _first_json_object(text: str) -> str | None:
    """Return the first balanced ``{...}`` substring, or None if there is none.

    Brace-aware and string-aware so quoted/nested braces don't confuse the
    match — lets us recover the object when the model wraps it in fences or
    surrounds it with prose."""
    start = text.find("{")
    if start == -1:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None


def _parse_json_reply(text: str) -> dict:
    """Recover a JSON object from a raw model reply, or raise ValueError.

    Models don't reliably obey "JSON only": replies come bare, fenced, or
    fenced-plus-trailing-prose. Try the fence-stripped whole reply first, then
    fall back to the first embedded JSON object."""
    stripped = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    for candidate in (stripped, _first_json_object(text)):
        if candidate is None:
            continue
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if not isinstance(parsed, dict):
            raise ValueError(f"model reply is valid JSON but not an object: {text[:200]!r}")
        return parsed
    raise ValueError(f"model reply is not JSON: {text[:200]!r}")


def converse_json(prompt: str, system: str | None = None, cfg: Config | None = None,
                  component: str = "other") -> dict:
    """``converse`` plus robust JSON extraction — the entry point triage and
    the LLM judge actually call, since both need a structured reply back from
    a model that may not perfectly follow the "respond with JSON" instruction.
    Forwards the component to the token-usage collector."""
    return _parse_json_reply(converse(prompt, system=system, cfg=cfg, component=component))
