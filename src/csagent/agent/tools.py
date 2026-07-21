"""Tool source assembly for the drafting agent: KB search and order/customer
lookups, each recording a tool-trace entry and an evidence ``Citation`` so the
draft can cite it (F2, F3). Identity for order/customer lookups always comes
from the case, never from LLM-supplied arguments (F6)."""

from pydantic import BaseModel

from gamelan import ToolSource

from csagent.deps import Deps
from csagent.models import Case, Citation


class SearchArgs(BaseModel):
    """LLM-supplied arguments for ``search_kb``: a free-text query only —
    no customer- or order-identifying fields, so there is nothing here for
    the tool-arg guardrail (F6) to police."""

    query: str


class LookupOrderArgs(BaseModel):
    """LLM-supplied arguments for ``lookup_order``. Deliberately has no
    customer-identifying field: ``order_id`` alone is not enough to read
    another customer's order, since ``lookup_order`` still filters results to
    ``case.customer_email`` (F6)."""

    order_id: str | None = None


def build_tool_source(case: Case, deps: Deps, trace: list[dict], evidence: list[Citation]) -> ToolSource:
    """Tools bound to THIS case. Identity comes from case.customer_email —
    the LLM never supplies it (PRD §5 injection firewall)."""
    tools = ToolSource()

    def next_marker() -> str:
        """Next evidence marker (``[1]``, ``[2]``, ...), numbered by total
        evidence gathered so far across all tools in this turn — shared state
        via the closed-over ``evidence`` list keeps markers unique and
        sequential regardless of which tool produced them."""
        return f"[{len(evidence) + 1}]"

    @tools.tool("search_kb", "Search Aurelia Home policies, FAQs, and guides")
    async def search_kb(args: SearchArgs) -> str:
        """KB search tool: retrieves top-k chunks for ``args.query``, appends
        each as a ``kb``-typed ``Citation`` to ``evidence``, and returns them
        to the LLM pre-labeled with their evidence markers so the draft can
        cite them directly (F2, F3)."""
        results = deps.retriever.search(args.query, k=4)
        trace.append({"tool": "search_kb", "args": args.model_dump(),
                      "result_summary": f"{len(results)} chunks"})
        lines = []
        for r in results:
            marker = next_marker()
            evidence.append(Citation(marker=marker, source_type="kb", source_id=r.chunk_id, snippet=r.text))
            lines.append(f"{marker} ({r.title}) {r.text}")
        return "\n\n".join(lines) if lines else "No results."

    @tools.tool("lookup_order", "Look up this customer's order(s). Omit order_id to list all.")
    async def lookup_order(args: LookupOrderArgs) -> str:
        """Order lookup tool: with ``order_id`` set, returns that order only
        if it belongs to ``case.customer_email`` (F6) — a mismatched or
        nonexistent order_id yields no results, never another customer's
        order. Without ``order_id``, lists every order for this case's
        customer. Each returned order becomes a ``tool``-typed ``Citation``."""
        if args.order_id:
            order = deps.orders.get(args.order_id)
            orders = [order] if order and order.customer_email == case.customer_email else []
        else:
            orders = deps.orders.list_for_customer(case.customer_email)
        summary = ", ".join(o.order_id for o in orders) or "none found"
        trace.append({"tool": "lookup_order", "args": args.model_dump(), "result_summary": summary})
        if not orders:
            return "No matching orders for this customer."
        lines = []
        for o in orders:
            marker = next_marker()
            text = o.model_dump_json()
            evidence.append(Citation(marker=marker, source_type="tool",
                                     source_id=f"lookup_order:{o.order_id}", snippet=text))
            lines.append(f"{marker} {text}")
        return "\n".join(lines)

    @tools.tool("lookup_customer", "Look up this customer's account record")
    async def lookup_customer(args) -> str:
        """Customer lookup tool: takes no LLM-supplied arguments at all —
        the only identity in play is ``case.customer_email`` (F6) — and
        returns the account record for this case's verified customer, if one
        exists, as a ``tool``-typed ``Citation``."""
        customer = deps.customers.get(case.customer_email)
        trace.append({"tool": "lookup_customer", "args": {}, "result_summary": case.customer_email})
        if customer is None:
            return "No customer record found for this email address."
        marker = next_marker()
        text = customer.model_dump_json()
        evidence.append(Citation(marker=marker, source_type="tool",
                                 source_id=f"lookup_customer:{customer.email}", snippet=text))
        return f"{marker} {text}"

    return tools
