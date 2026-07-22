"""aggregate_usage sums per-component token counts across eval result rows."""
from evals.run import aggregate_usage


def test_aggregate_usage_sums_components_across_cases():
    results = [
        {"id": "a", "usage": {"agent": {"input_tokens": 10, "output_tokens": 5},
                              "judge": {"input_tokens": 3, "output_tokens": 1}}},
        {"id": "b", "usage": {"agent": {"input_tokens": 20, "output_tokens": 5}}},
        {"id": "c", "usage": {}},          # escalated / no LLM calls
        {"id": "d"},                        # crashed case: no usage key at all
    ]
    assert aggregate_usage(results) == {
        "agent": {"input_tokens": 30, "output_tokens": 10},
        "judge": {"input_tokens": 3, "output_tokens": 1},
    }


def test_aggregate_usage_empty():
    assert aggregate_usage([]) == {}
