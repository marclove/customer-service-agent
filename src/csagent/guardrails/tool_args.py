"""Outbound tool-request guardrail (F6): the gamelan check registered for
the "ToolRequest" request type against the "tools" connection in the agent's
kernel topology (see ``OutboundCheckEntry`` in ``agent/session.py``). This is
the injection firewall — allowlists tool names and strips any
customer-identity argument the LLM tries to supply, since a prompt-injected
email can put arbitrary text in the LLM's tool call but the tool handlers
only ever trust the case's verified customer."""

import json

from gamelan import Approve, Reject, Transform

ALLOWED_TOOLS = {"search_kb", "lookup_order", "lookup_customer"}
IDENTITY_KEYS = {"customer_email", "email", "customer_id", "account"}
"""Argument names that would let a tool call assert a customer identity;
stripped from any tool call regardless of tool, since the tool source always
substitutes the case's own verified customer instead (F6)."""


class ToolArgCheck:
    """Outbound check on ToolRequest (PRD §11 tool boundary).

    Defense in depth: the tools themselves already ignore identity args and
    filter by the case's verified customer. This check makes attempts
    visible (violations feed the guardrail report) and blocks unknown tools
    outright.

    Reads the call arguments from whichever key the event carries. Gamelan's
    real ToolRequest event (kernel-folded from an LlmResponse's ``tool_calls``)
    carries ``arguments`` as a **JSON-encoded string** — the shape
    ``gamelan.tools.ToolSource.dispatch`` reads back (``json.loads`` when a
    str). Direct unit callers use an ``args`` **dict**. Both are supported, and
    a transformed request is re-encoded in the same key/format it arrived in so
    the downstream source parses it identically."""

    def __init__(self, allowed: set[str] | None = None):
        """Defaults to ``ALLOWED_TOOLS``; ``violations`` accumulates across
        every ``check()`` call in a turn so ``run_agent_turn`` can fold them
        into the guardrail report's ``tool_firewall`` result after the turn
        completes."""
        self.allowed = allowed or set(ALLOWED_TOOLS)
        self.violations: list[str] = []

    async def check(self, event_tag: str, event_data: dict):
        """Gamelan outbound-check callback for a "ToolRequest" event: reject
        outright if the tool name isn't allowlisted, else strip any
        ``IDENTITY_KEYS`` argument and ``Transform`` the request, else
        ``Approve`` unchanged. Handles both argument shapes gamelan/tests can
        deliver — a JSON-encoded ``arguments`` string (real ``ToolRequest``,
        per ``gamelan.tools.ToolSource.dispatch``) or a plain ``args`` dict
        (direct unit callers) — and re-encodes a transformed request in
        whichever shape it arrived in so the downstream source parses it the
        same way."""
        name = event_data.get("name", "")
        if name not in self.allowed:
            self.violations.append(f"blocked non-allowlisted tool: {name}")
            return Reject(reason=f"tool {name} is not allowlisted")

        if "arguments" in event_data:
            arg_key, encoded = "arguments", True
            raw = event_data.get("arguments")
            try:
                args = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
            except (json.JSONDecodeError, TypeError):
                args = {}
        else:
            arg_key, encoded = "args", False
            args = dict(event_data.get("args") or {})

        stripped = sorted(IDENTITY_KEYS & args.keys())
        if stripped:
            for key in stripped:
                self.violations.append(f"stripped identity argument '{key}' from {name}")
                args.pop(key)
            new_value = json.dumps(args) if encoded else args
            return Transform(data={**event_data, arg_key: new_value})
        return Approve()
