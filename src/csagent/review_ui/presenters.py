"""Pure presentation helpers for the review console. No I/O and no template
rendering — each function maps model data to a display-ready value. Kept in
their own module (rather than inline in templates or ``app.py``) so they are
unit-testable without spinning up FastAPI, and registered as Jinja filters in
``review_ui.app``."""

from datetime import datetime, timezone

from csagent.models import ReviewItem


def _failed_count(item: ReviewItem) -> int:
    return sum(1 for r in item.guardrail_report.results if not r.passed)


def risk_level(item: ReviewItem) -> str:
    """High/medium/low risk badge level for a pending draft, from its guardrail
    verdict and reviewer flags. ``needs_attention`` alone is medium; combined
    with two or more total signals (failed checks + flags) it escalates to
    high. A clean report with no flags is low."""
    signals = _failed_count(item) + len(item.flags)
    if item.guardrail_report.needs_attention and signals >= 2:
        return "high"
    if item.guardrail_report.needs_attention or signals >= 1:
        return "medium"
    return "low"


def guardrail_summary(item: ReviewItem) -> str:
    """One-cell summary of the guardrail report: ``"N failed"`` when any check
    failed, ``"all pass"`` when every check passed, ``"—"`` when no checks ran."""
    if not item.guardrail_report.results:
        return "—"
    failed = _failed_count(item)
    return f"{failed} failed" if failed else "all pass"


def format_edit_distance(value: float | None) -> str:
    """Normalized edit distance (0..1) as a whole-percent string, or ``"—"``
    when unset (e.g. a plain approve before send has filled it in)."""
    if value is None:
        return "—"
    return f"{round(value * 100)}%"


def format_tool_args(args: dict) -> str:
    """Tool-call args as compact ``"k=v, k=v"`` text instead of a raw Python
    dict repr, so the tool trace scans cleanly."""
    if not args:
        return "—"
    return ", ".join(f"{k}={v}" for k, v in args.items())


def format_relative_time(iso: str, now: datetime | None = None) -> str:
    """An ISO-8601 timestamp as a short relative string (``"just now"``,
    ``"2m ago"``, ``"3h ago"``, ``"4d ago"``) falling back to the calendar
    date for anything older than a week. ``now`` is injectable for testing."""
    ts = datetime.fromisoformat(iso)
    now = now or datetime.now(timezone.utc)
    secs = (now - ts).total_seconds()
    if secs < 60:
        return "just now"
    minutes = int(secs // 60)
    if minutes < 60:
        return f"{minutes}m ago"
    hours = minutes // 60
    if hours < 24:
        return f"{hours}h ago"
    days = hours // 24
    if days < 7:
        return f"{days}d ago"
    return ts.strftime("%Y-%m-%d")
