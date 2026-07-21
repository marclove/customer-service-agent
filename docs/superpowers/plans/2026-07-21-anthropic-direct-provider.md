# Config-Switchable LLM Provider (Anthropic Direct + Bedrock) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Route the POC's chat calls (agent drafting, LLM judges, triage) through LiteLLM behind a config switch so the POC works now against the direct Anthropic API, while keeping the Bedrock production path one config value away.

**Architecture:** A single `chat_model(cfg)` helper in `config.py` returns the LiteLLM model string for the configured provider (`anthropic/…` or `bedrock/…`). The agent's `_default_llm_source` and the judges/triage `converse()` both route through it. Embeddings stay on Bedrock Titan (works on the dev account). The offline test suite is provider-agnostic (scripted LLM double + mocked `converse_json`) and stays green; the misleading `bedrock` pytest marker is renamed to `live`.

**Tech Stack:** Python 3.11, LiteLLM (already installed, `anthropic`/`bedrock` model-string routing), `ANTHROPIC_API_KEY` (already set), pytest.

**Spec:** `docs/superpowers/specs/2026-07-21-anthropic-direct-provider-design.md`

## Global Constraints

- Python 3.11 (mise); venv at `.venv`; activate with `source .venv/bin/activate`.
- `ANTHROPIC_API_KEY` is already set in the environment; `litellm` is already installed. Do NOT add dependencies.
- New `Config` fields: `llm_provider: str = "anthropic"` (env `LLM_PROVIDER`), `anthropic_model_id: str = "claude-sonnet-4-5"` (env `ANTHROPIC_MODEL_ID`). Keep the existing `bedrock_model_id`.
- `chat_model(cfg)` returns `f"anthropic/{cfg.anthropic_model_id}"` for provider `anthropic`, `f"bedrock/{cfg.bedrock_model_id}"` for `bedrock`, and raises `ValueError` for anything else.
- All chat routing goes through `chat_model(cfg)`. Embeddings (`TitanEmbedder`/`bedrock_client()`) are unchanged.
- `converse`/`converse_json` keep their exact signatures; the `_parse_json_reply` non-dict guard stays. `converse` uses `litellm.completion(model=chat_model(cfg), messages=[...system?, user], max_tokens=1024, temperature=0.0, drop_params=True)` and returns `resp.choices[0].message.content`.
- The pytest marker `bedrock` is renamed to `live` everywhere (it now means "calls a real LLM provider", not Bedrock specifically); `pyproject` `addopts` becomes `-m 'not live'`. Default `pytest` runs exclude live tests and must stay green.
- Commits: conventional commits.

---

### Task 1: The provider switch — `chat_model` + Config fields

**Files:**
- Modify: `src/csagent/config.py`
- Test: `tests/test_chat_model.py` (create)

**Interfaces:**
- Consumes: `Config` (existing dataclass).
- Produces: `Config.llm_provider: str`, `Config.anthropic_model_id: str` (both with env overrides), and `chat_model(cfg: Config | None = None) -> str` in `csagent.config`. Tasks 2/3 import `chat_model` from `csagent.config`.

- [ ] **Step 1: Write the failing test**

`tests/test_chat_model.py`:

```python
import pytest

from csagent.config import Config, chat_model


def test_anthropic_provider_string():
    cfg = Config(llm_provider="anthropic", anthropic_model_id="claude-sonnet-4-5")
    assert chat_model(cfg) == "anthropic/claude-sonnet-4-5"


def test_bedrock_provider_string():
    cfg = Config(llm_provider="bedrock", bedrock_model_id="us.anthropic.claude-x")
    assert chat_model(cfg) == "bedrock/us.anthropic.claude-x"


def test_default_provider_is_anthropic():
    # Default config routes to the direct Anthropic API.
    assert chat_model(Config()).startswith("anthropic/")


def test_unknown_provider_raises():
    with pytest.raises(ValueError):
        chat_model(Config(llm_provider="oracle"))


def test_env_overrides(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "bedrock")
    monkeypatch.setenv("ANTHROPIC_MODEL_ID", "claude-sonnet-5")
    cfg = Config()
    assert cfg.llm_provider == "bedrock"
    assert cfg.anthropic_model_id == "claude-sonnet-5"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `source .venv/bin/activate && pytest tests/test_chat_model.py -v`
Expected: FAIL — `ImportError: cannot import name 'chat_model'` (and `Config` has no `llm_provider`).

- [ ] **Step 3: Add the fields and helper to config.py**

In `src/csagent/config.py`, add two fields to the `Config` dataclass (place them right after the existing `bedrock_model_id`/`embed_model_id` block, before `sessions_dir`):

```python
    llm_provider: str = field(default_factory=lambda: _env("LLM_PROVIDER", "anthropic"))
    anthropic_model_id: str = field(
        default_factory=lambda: _env("ANTHROPIC_MODEL_ID", "claude-sonnet-4-5")
    )
```

Then add this module-level function (after the `Config` dataclass, near `aws_client`/`bedrock_client`):

```python
def chat_model(cfg: Config | None = None) -> str:
    """LiteLLM model string for the configured chat provider (I0/provider-switch).

    'anthropic' -> the direct Anthropic Messages API (needs ANTHROPIC_API_KEY);
    'bedrock'   -> Amazon Bedrock (needs AWS creds + model access). Embeddings do
    NOT go through this — they always use Bedrock Titan via bedrock_client()."""
    cfg = cfg or Config()
    if cfg.llm_provider == "anthropic":
        return f"anthropic/{cfg.anthropic_model_id}"
    if cfg.llm_provider == "bedrock":
        return f"bedrock/{cfg.bedrock_model_id}"
    raise ValueError(f"unknown llm_provider: {cfg.llm_provider!r}")
```

(`_env` and `field` are already imported/defined at the top of the file.)

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_chat_model.py -v`
Expected: 5 PASS.

- [ ] **Step 5: Confirm no regression to config tests**

Run: `pytest tests/test_config.py -v`
Expected: all PASS (new fields have defaults; existing behavior unchanged).

- [ ] **Step 6: Commit**

```bash
git add src/csagent/config.py tests/test_chat_model.py
git commit -m "feat: chat_model() provider switch (anthropic default, bedrock retained)"
```

---

### Task 2: Route agent drafting + judges/triage through `chat_model`

**Files:**
- Modify: `src/csagent/agent/session.py` (`_default_llm_source`)
- Modify: `src/csagent/llm.py` (`converse`)
- Test: `tests/test_llm_converse.py` (extend — add an offline `converse` test that mocks litellm)

**Interfaces:**
- Consumes: `chat_model` (Task 1).
- Produces: `converse()` now calls `litellm.completion(...)` (same signature/return contract); `_default_llm_source(deps)` now builds `LiteLLMSource(model=chat_model(deps.cfg))`. No caller changes.

- [ ] **Step 1: Write the failing test (offline — mock litellm)**

The existing `tests/test_llm_converse.py` tests `_parse_json_reply` (pure) and has a live round-trip test. Add an offline test that `converse` calls litellm and extracts the text, so the new internals are covered without a network call. Add to `tests/test_llm_converse.py`:

```python
from unittest.mock import MagicMock, patch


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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_llm_converse.py::test_converse_uses_litellm_and_extracts_text -v`
Expected: FAIL — `csagent.llm` has no `litellm` attribute (still on Bedrock Converse).

- [ ] **Step 3: Rewrite `converse` in llm.py to use LiteLLM**

Replace the top of `src/csagent/llm.py` (the imports and the `converse` function) with:

```python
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
```

Leave `_parse_json_reply` and `converse_json` below it exactly as they are (the non-dict guard stays). The `from csagent.config import Config, bedrock_client` import is replaced by `from csagent.config import Config, chat_model` — `bedrock_client` is no longer used in this file.

- [ ] **Step 4: Update the agent's default LLM source in session.py**

In `src/csagent/agent/session.py`, change `_default_llm_source`:

```python
def _default_llm_source(deps: Deps):
    # Lazy import: the litellm provider is only needed for real turns; tests
    # inject an llm_source. Routes to the configured provider via chat_model —
    # 'anthropic/…' (direct API) by default, 'bedrock/…' when configured.
    from gamelan.providers.litellm import LiteLLMSource

    from csagent.config import chat_model

    return LiteLLMSource(model=chat_model(deps.cfg))
```

(Replace the previous `return LiteLLMSource(model=f"bedrock/{deps.cfg.bedrock_model_id}")`.)

- [ ] **Step 5: Run tests to verify they pass**

Run: `pytest tests/test_llm_converse.py -v`
Expected: the offline tests PASS (the new one plus the existing `_parse_json_reply` tests); the `live`-marked round-trip test is deselected by default.

- [ ] **Step 6: Confirm the offline suite is still green**

Run: `pytest -q` (LocalStack should be up: `docker compose up -d localstack`)
Expected: same pass count as before this change (the agent/judge/triage unit tests use the scripted double and mocked `converse_json`, so they are provider-agnostic), plus the one new offline test. No failures.

- [ ] **Step 7: Commit**

```bash
git add src/csagent/llm.py src/csagent/agent/session.py tests/test_llm_converse.py
git commit -m "feat: route agent + judges/triage chat through chat_model (LiteLLM)"
```

---

### Task 3: Rename `bedrock` marker → `live`, add a live smoke test, run it once

**Files:**
- Modify: `pyproject.toml` (marker registration + `addopts`)
- Modify: `evals/test_gold_set.py` (marker)
- Modify: `tests/test_llm_converse.py` (marker)
- Rename + modify: `tests/test_bedrock_live.py` → `tests/test_live_llm.py` (markers + docstring + add a converse_json live smoke test)

**Interfaces:**
- Consumes: everything above; the real Anthropic API.
- Produces: the `live` marker (excluded by default), and a proof the direct-Anthropic path works end to end.

- [ ] **Step 1: Rename the marker in pyproject.toml**

In `pyproject.toml`:
- Change `addopts = "-m 'not bedrock'"` → `addopts = "-m 'not live'"`.
- In the `markers` list, change the line `"bedrock: calls real Bedrock in the dev AWS account",` → `"live: calls a real LLM provider (Anthropic API or Bedrock)",`.

- [ ] **Step 2: Rename the marker in the two test files that keep their names**

In `evals/test_gold_set.py`: change `pytestmark = [pytest.mark.localstack, pytest.mark.bedrock]` → `pytestmark = [pytest.mark.localstack, pytest.mark.live]`.

In `tests/test_llm_converse.py`: change `pytestmark_live = pytest.mark.bedrock` → `pytestmark_live = pytest.mark.live`, and the `@pytest.mark.bedrock` on `test_converse_live_roundtrip` → `@pytest.mark.live`. (The live round-trip now hits the Anthropic API and is the isolated judge/triage-path live call.)

- [ ] **Step 3: Rename the live pipeline test file and update its markers/docstring**

```bash
git mv tests/test_bedrock_live.py tests/test_live_llm.py
```

In `tests/test_live_llm.py`:
- Change the module docstring's first line from `"""End-to-end with the REAL Bedrock model. Run explicitly:` and the command `pytest -m bedrock tests/test_bedrock_live.py -v` to:
  `"""End-to-end with a REAL LLM provider (Anthropic API by default). Run explicitly:` / `    pytest -m live tests/test_live_llm.py -v`. Update the "Requires" line to: `Requires: LocalStack up, fixtures seeded, the KB index built (python -m csagent.retrieval.build), and ANTHROPIC_API_KEY set (or dev-account creds + LLM_PROVIDER=bedrock).`
- Change `pytestmark = [pytest.mark.localstack, pytest.mark.bedrock]` → `pytestmark = [pytest.mark.localstack, pytest.mark.live]`.
- Change the standalone `@pytest.mark.bedrock` (on the redraft test) → `@pytest.mark.live`.

- [ ] **Step 4: Add a converse_json live smoke test to test_live_llm.py**

Append to `tests/test_live_llm.py` (this isolates the judge/triage `converse` path against the live provider, complementing the pipeline test which exercises agent + judges + triage together):

```python
def test_converse_json_live_returns_object():
    """The judges/triage one-shot path works against the live provider."""
    from csagent.llm import converse_json

    verdict = converse_json(
        'Reply with ONLY this JSON and nothing else: {"ok": true}',
        system="You reply with JSON only.",
    )
    assert isinstance(verdict, dict) and verdict.get("ok") is True
```

- [ ] **Step 5: Confirm the default (offline) suite still collects cleanly and is green**

Run: `pytest -q`
Expected: all non-live tests pass; live tests (now `-m 'not live'`-excluded) are deselected. The deselected count should equal the old bedrock-deselected count plus the one new `test_converse_json_live_returns_object`. No collection errors from the renamed file or marker.

Also verify no stale references remain:
Run: `grep -rn "mark.bedrock\|not bedrock\|test_bedrock_live" tests evals pyproject.toml`
Expected: no output.

- [ ] **Step 6: Run the live smoke tests once against Anthropic (the "works now" proof)**

Prep (idempotent): `docker compose up -d localstack && python -m csagent.bootstrap && python -m csagent.stores.fixtures && python -m csagent.retrieval.build`

Run the two isolated one-shot live calls first (cheap):
Run: `pytest -m live tests/test_llm_converse.py::test_converse_live_roundtrip tests/test_live_llm.py::test_converse_json_live_returns_object -v`
Expected: 2 PASS — proves the direct Anthropic chat path works.

Then one full live pipeline case:
Run: `pytest -m live "tests/test_live_llm.py::test_wismo_draft_mentions_real_order_state" -v`
Expected: PASS — a real Anthropic-drafted reply grounded in the looked-up order (agent + judges + triage all live). If LiteLLM raises on the `anthropic/claude-sonnet-4-5` model string, confirm `ANTHROPIC_API_KEY` is set and the model id is current; do not fall back to Bedrock (it's unauthorized).

Do NOT run the full 40-case gold set (`evals/test_gold_set.py`) — that is the user's to trigger.

- [ ] **Step 7: Commit**

```bash
git add pyproject.toml evals/test_gold_set.py tests/test_llm_converse.py tests/test_live_llm.py
git commit -m "refactor: rename bedrock pytest marker to live; add direct-Anthropic live smoke test"
```

---

## Notes for the implementer

- **The default provider is `anthropic`** — with `ANTHROPIC_API_KEY` set, the whole pipeline runs against the direct Anthropic API with no further config. To use Bedrock (when access is granted), set `LLM_PROVIDER=bedrock`.
- **Embeddings never change provider.** `TitanEmbedder` and `bedrock_client()` stay on Bedrock Titan (Amazon's own model, authorized on the dev account). Do not route embeddings through `chat_model`.
- **The offline suite is the gate.** It must stay green with no behavioral change — the agent tests inject a scripted `llm_source` and the judge/triage tests mock `converse_json`, so none of them hit a real provider. Only the `live`-marked tests do.
