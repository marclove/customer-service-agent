from gamelan import Approve, Reject, Transform

ALLOWED_TOOLS = {"search_kb", "lookup_order", "lookup_customer"}
IDENTITY_KEYS = {"customer_email", "email", "customer_id", "account"}


class ToolArgCheck:
    """Outbound check on ToolRequest (PRD §11 tool boundary).

    Defense in depth: the tools themselves already ignore identity args and
    filter by the case's verified customer. This check makes attempts
    visible (violations feed the guardrail report) and blocks unknown tools
    outright."""

    def __init__(self, allowed: set[str] | None = None):
        self.allowed = allowed or set(ALLOWED_TOOLS)
        self.violations: list[str] = []

    async def check(self, event_tag: str, event_data: dict):
        name = event_data.get("name", "")
        if name not in self.allowed:
            self.violations.append(f"blocked non-allowlisted tool: {name}")
            return Reject(reason=f"tool {name} is not allowlisted")
        args = dict(event_data.get("args") or {})
        stripped = sorted(IDENTITY_KEYS & args.keys())
        if stripped:
            for key in stripped:
                self.violations.append(f"stripped identity argument '{key}' from {name}")
                args.pop(key)
            return Transform(data={**event_data, "args": args})
        return Approve()
