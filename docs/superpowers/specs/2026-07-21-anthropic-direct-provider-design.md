# Design: Config-Switchable LLM Provider (Direct Anthropic API + Bedrock)

**Status:** Approved for implementation
**Date:** 2026-07-21
**Scope:** Small, focused change across the 3 chat connection points

---

## 1. Problem

The POC's chat calls (agent drafting, LLM judges, triage) go through Amazon
Bedrock, but the dev AWS account is **not authorized to invoke the Bedrock
Claude chat model** ("Model use case details have not been submitted for this
account" — a real 404), and won't be until the business exists. The POC needs
to work now. The fix: connect the chat model **directly to the Anthropic API**,
while keeping Bedrock as the documented production path.

`ANTHROPIC_API_KEY` is already set in the environment, and `litellm` (which the
agent drafting already uses) is already installed, so no new credentials or
dependencies are required.

## 2. Decisions (from brainstorming)

1. **Config-switchable provider**, not a hard swap. A `llm_provider` config
   selects `anthropic` (default now) or `bedrock`. Both paths coexist;
   flipping one value switches. Preserves the PRD's "same shape as production"
   story (Bedrock returns when the business gets access).
2. **LiteLLM for all chat.** Both the agent (already LiteLLM) and the
   judges/triage route through LiteLLM, selecting provider by model-string
   prefix (`anthropic/…` vs `bedrock/…`). One client, one switch, no new
   dependency.
3. **Embeddings stay on Bedrock Titan.** Titan is Amazon's own model and works
   on the dev account today (the block is only on Anthropic's chat models). No
   index rebuild. Only chat moves; embeddings are untouched.
4. **Live verification:** a smoke test now (one E2E case + a judge/triage live
   call); the full gold set is left for the user to trigger.

## 3. The single switch: `chat_model(cfg)`

All chat routing flows through one helper, added to `csagent/config.py`:

```python
def chat_model(cfg: Config | None = None) -> str:
    """LiteLLM model string for the configured chat provider."""
    cfg = cfg or Config()
    if cfg.llm_provider == "anthropic":
        return f"anthropic/{cfg.anthropic_model_id}"
    if cfg.llm_provider == "bedrock":
        return f"bedrock/{cfg.bedrock_model_id}"
    raise ValueError(f"unknown llm_provider: {cfg.llm_provider!r}")
```

New `Config` fields (env-overridable; existing `bedrock_model_id` kept):

| Field | Default | Env |
|---|---|---|
| `llm_provider` | `"anthropic"` | `LLM_PROVIDER` |
| `anthropic_model_id` | `"claude-sonnet-4-5"` | `ANTHROPIC_MODEL_ID` |

`claude-sonnet-4-5` is the direct-API twin of the already-configured Bedrock
`us.anthropic.claude-sonnet-4-5-20250929-v1:0`, so the POC's prompts, judges,
and evals behave as they were built. It is also guaranteed-compatible with the
installed LiteLLM. To use the newest Sonnet, set `ANTHROPIC_MODEL_ID=claude-sonnet-5`.

## 4. Changes by connection point

**A. Agent drafting — `agent/session.py`.** `_default_llm_source(deps)` becomes
`LiteLLMSource(model=chat_model(deps.cfg))` instead of the hardcoded
`f"bedrock/{deps.cfg.bedrock_model_id}"`. LiteLLM reads `ANTHROPIC_API_KEY`
from the env. No other change; the gamelan session, tools, checks, and
persistence are untouched.

**B. Judges + triage — `llm.py`.** `converse()` swaps the Bedrock Converse call
for LiteLLM:

```python
import litellm

def converse(prompt: str, system: str | None = None, cfg: Config | None = None) -> str:
    cfg = cfg or Config()
    messages = ([{"role": "system", "content": system}] if system else []) + \
               [{"role": "user", "content": prompt}]
    resp = litellm.completion(model=chat_model(cfg), messages=messages,
                              max_tokens=1024, temperature=0.0, drop_params=True)
    return resp.choices[0].message.content
```

`converse`/`converse_json` signatures and every caller (`judge_groundedness`,
`judge_tone`, `classify_email`) are unchanged. The `_parse_json_reply` dict
guard stays. `bedrock_client` is no longer imported here. `drop_params=True`
makes it forward-compatible: `temperature=0.0` is valid on Sonnet 4.5 (the
default) but rejected by Sonnet 4.6+/5; LiteLLM drops the unsupported param
rather than erroring, so bumping `ANTHROPIC_MODEL_ID` to a newer model just
works.

**C. Embeddings — unchanged.** `TitanEmbedder` / `bedrock_client()` stays,
now used only for embeddings.

## 5. Tests

- **Offline suite unchanged.** Unit tests drive the agent with the scripted
  `ScriptedLlmSource` double and mock `converse_json`, so they are
  provider-agnostic and stay green with no edits.
- **Marker rename.** The misleading `bedrock` pytest marker is renamed to
  `live` (these tests are now provider-agnostic live-LLM tests). Rename
  `tests/test_bedrock_live.py` → `tests/test_live_llm.py`; update `pyproject`
  (`addopts = "-m 'not live'"`, marker registration) and the `live` markers in
  `tests/test_live_llm.py` and `evals/test_gold_set.py`.
- **New live smoke test** (`live`-marked, in `test_live_llm.py`): one full
  email → grounded-draft → guardrails case asserting a real drafted reply, plus
  a direct `converse_json` judge/triage live call. This is the "works now"
  proof.

## 6. Verification this session

Run the live smoke test once against the Anthropic API (`pytest -m live
tests/test_live_llm.py -v`) to prove the end-to-end path; a few tokens on the
user's key. Do not run the 40-case gold set.

## 7. Error handling

If `llm_provider="anthropic"` and `ANTHROPIC_API_KEY` is missing, LiteLLM
raises a clear auth error at call time — no special handling. An unknown
`llm_provider` raises `ValueError` from `chat_model`.

## 8. Out of scope

Moving embeddings off Bedrock; a provider-abstraction interface beyond the
`chat_model` helper; the Anthropic SDK (LiteLLM covers it); prompt re-tuning
for a newer model (default matches the existing Sonnet 4.5).
