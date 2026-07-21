import json
import re

from csagent.config import Config, bedrock_client


def converse(prompt: str, system: str | None = None, cfg: Config | None = None) -> str:
    cfg = cfg or Config()
    kwargs = {
        "modelId": cfg.bedrock_model_id,
        "messages": [{"role": "user", "content": [{"text": prompt}]}],
        "inferenceConfig": {"maxTokens": 1024, "temperature": 0.0},
    }
    if system:
        kwargs["system"] = [{"text": system}]
    resp = bedrock_client(cfg).converse(**kwargs)
    return resp["output"]["message"]["content"][0]["text"]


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
