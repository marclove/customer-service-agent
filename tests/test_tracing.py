from opentelemetry import trace

from csagent.observability import tracing


def test_unconfigured_is_inert():
    tracing._reset_for_tests()
    assert tracing.turn_hooks() == []
    with tracing.stage_span("ingest", "C-1"):   # must not raise
        pass


def test_configure_produces_hook_and_spans():
    tracing._reset_for_tests()
    tracing.configure(service_name="cs-agent-test")
    assert len(tracing.turn_hooks()) == 1
    with tracing.stage_span("agent_turn", "C-2"):
        span = trace.get_current_span()
        assert span.is_recording()


def test_context_roundtrip():
    tracing._reset_for_tests()
    tracing.configure(service_name="cs-agent-test")
    with tracing.stage_span("ingest", "C-3"):
        carrier = tracing.inject_context()
    assert "traceparent" in carrier
    ctx = tracing.context_from(carrier)
    assert ctx is not None


def test_configure_is_idempotent():
    tracing._reset_for_tests()
    tracing.configure()
    tracing.configure()
    assert len(tracing.turn_hooks()) == 1
