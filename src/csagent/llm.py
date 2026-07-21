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


def _parse_json_reply(text: str) -> dict:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as e:
        raise ValueError(f"model reply is not JSON: {text[:200]!r}") from e
    if not isinstance(parsed, dict):
        raise ValueError(f"model reply is valid JSON but not an object: {text[:200]!r}")
    return parsed


def converse_json(prompt: str, system: str | None = None, cfg: Config | None = None) -> dict:
    return _parse_json_reply(converse(prompt, system=system, cfg=cfg))
