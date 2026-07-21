from contextlib import contextmanager

from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.propagate import extract, inject

_HOOK = None
_TRACER = None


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
    return [_HOOK] if _HOOK is not None else []


@contextmanager
def stage_span(name: str, case_id: str):
    if _TRACER is None:
        yield None
        return
    with _TRACER.start_as_current_span(name, attributes={"case.id": case_id, "stage": name}) as span:
        yield span


def inject_context() -> dict[str, str]:
    carrier: dict[str, str] = {}
    inject(carrier)
    return carrier


def context_from(carrier: dict):
    return extract(carrier) if carrier else otel_context.get_current()


def _reset_for_tests() -> None:
    global _HOOK, _TRACER
    _HOOK = None
    _TRACER = None
