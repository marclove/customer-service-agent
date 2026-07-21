"""Observability: OTel wiring shared by the durable workflow and the gamelan
agent session (F11). One trace per case spans ingest -> agent turn -> review
wait -> send; ``configure()`` registers the global TracerProvider (via
gamelan's hook) that both workflow stage spans and gamelan's own internal
spans attach to, and the inject/extract helpers let the trace resume across
the out-of-process gap between queuing a draft and a reviewer's decision."""

from contextlib import contextmanager

from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.propagate import extract, inject

_HOOK = None  # gamelan OTelHook, passed to run_turn so session-internal spans join our trace
_TRACER = None  # module-level tracer for stage_span; unset (None) means tracing was never configured


def configure(service_name: str = "cs-agent", endpoint: str | None = None) -> None:
    """Idempotent OTel setup. gamelan's configure_tracing registers the global
    TracerProvider; our stage spans use the same provider so workflow and
    session spans share one trace."""
    global _HOOK, _TRACER
    if _HOOK is not None:
        return
    from gamelan.otel import configure_tracing

    _HOOK = configure_tracing(service_name=service_name, endpoint=endpoint,
                              capture_content=True, agent_name="cs-agent")
    _TRACER = trace.get_tracer("csagent")


def turn_hooks() -> list:
    """Hooks list to pass to gamelan's ``run_turn`` so LLM/tool/check spans it
    emits land on the same trace as our stage spans; empty (no-op) if
    ``configure()`` was never called."""
    return [_HOOK] if _HOOK is not None else []


@contextmanager
def stage_span(name: str, case_id: str):
    """Context manager wrapping one workflow stage (e.g. "ingest", "queue",
    "send") in its own child span tagged with ``case.id``. Yields ``None``
    and does nothing if tracing was never configured, so call sites don't
    need to guard against that case (F11)."""
    if _TRACER is None:
        yield None
        return
    with _TRACER.start_as_current_span(name, attributes={"case.id": case_id, "stage": name}) as span:
        yield span


def inject_context() -> dict[str, str]:
    """Serialize the current OTel context (trace/span ids) into a plain dict
    so it can be stored on ``Case.trace_context`` and later resumed by
    ``context_from``, bridging the trace across the durable workflow's
    out-of-process wait for a human decision (F11)."""
    carrier: dict[str, str] = {}
    inject(carrier)
    return carrier


def context_from(carrier: dict):
    """Reconstruct an OTel context from a carrier produced by
    ``inject_context``; falls back to the ambient current context if
    ``carrier`` is empty (e.g. tracing wasn't configured when the case was
    created)."""
    return extract(carrier) if carrier else otel_context.get_current()


def _reset_for_tests() -> None:
    """Clear the module-level tracer/hook singletons so each test starts as
    if ``configure()`` had never been called; ``configure()`` is otherwise
    idempotent and would no-op on a second call within the same process."""
    global _HOOK, _TRACER
    _HOOK = None
    _TRACER = None
