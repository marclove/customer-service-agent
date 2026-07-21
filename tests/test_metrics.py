import json

import pytest

from csagent.observability.metrics import record_case_metrics
from csagent.workflow.orchestrator import process_decision
from tests.test_review_queue import deps, legit, queue_one

pytestmark = pytest.mark.localstack


def test_record_appends_jsonl(tmp_path, deps):
    deps.cfg.metrics_path = str(tmp_path / "m.jsonl")
    record_case_metrics("C-1", "queued", cfg=deps.cfg, latency_s=1.25, flags=[])
    record_case_metrics("C-1", "decided", cfg=deps.cfg, decision="approve")
    lines = [json.loads(l) for l in open(deps.cfg.metrics_path)]
    assert [l["event"] for l in lines] == ["queued", "decided"]
    assert lines[0]["latency_s"] == 1.25 and "ts" in lines[0]


async def test_pipeline_emits_metrics_events(tmp_path, deps):
    deps.cfg.metrics_path = str(tmp_path / "m.jsonl")
    case, _ = await queue_one(deps)
    await process_decision(case.case_id, "approve", deps)
    events = [json.loads(l) for l in open(deps.cfg.metrics_path)]
    by_event = {e["event"]: e for e in events if e["case_id"] == case.case_id}
    assert "queued" in by_event and "decided" in by_event
    assert by_event["queued"]["outcome"] == "draft"
    assert by_event["decided"]["decision"] == "approve"
    assert by_event["decided"]["edit_distance"] == 0.0


async def test_trace_context_stored_on_case(deps):
    from csagent.observability import tracing
    tracing.configure(service_name="cs-agent-test")
    case, _ = await queue_one(deps)
    assert "traceparent" in deps.cases.get(case.case_id).trace_context
