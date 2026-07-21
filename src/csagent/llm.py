import json
import re

import litellm

from csagent.config import Config, chat_model


def converse(prompt: str, system: str | None = None, cfg: Config | None = None) -> str:
    """One-shot chat completion for judges/triage, via the configured provider.

    Routed through LiteLLM (chat_model): 'anthropic/…' hits the direct Anthropic
    API, 'bedrock/…' hits Bedrock. drop_params=True lets a newer model that
    rejects temperature just work (temperature=0.0 is valid on Sonnet 4.5)."""
    cfg = cfg or Config()
    messages = ([{"role": "system", "content": system}] if system else []) + [
        {"role": "user", "content": prompt}
    ]
    resp = litellm.completion(
        model=chat_model(cfg), messages=messages,
        max_tokens=1024, temperature=0.0, drop_params=True,
    )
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
    # Models don't reliably obey "JSON only": replies come bare, fenced, or
    # fenced-plus-trailing-prose. Try the fence-stripped whole reply first, then
    # fall back to the first embedded JSON object.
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


def converse_json(prompt: str, system: str | None = None, cfg: Config | None = None) -> dict:
    return _parse_json_reply(converse(prompt, system=system, cfg=cfg))
