"""Gold-set evals — live LLM provider (Anthropic API or Bedrock). Run:
    docker compose up -d && python -m csagent.bootstrap && \
    python -m csagent.stores.fixtures && python -m csagent.retrieval.build
    pytest -m live evals/test_gold_set.py -v
"""
import pytest

from evals.harness import evaluate, load_fixtures, run_case

pytestmark = [pytest.mark.localstack, pytest.mark.live]

FIXTURES = load_fixtures()


@pytest.fixture
def deps(localstack, tmp_path):
    from csagent.deps import Deps
    d = Deps.default()
    d.cfg.sessions_dir = str(tmp_path)
    return d


@pytest.mark.parametrize("fixture", FIXTURES, ids=[f["id"] for f in FIXTURES])
async def test_gold_case(fixture, deps):
    case, result, post_states = await run_case(fixture, deps)
    failures = evaluate(fixture, case, result, deps, post_states)
    assert failures == [], "\n".join(failures)
