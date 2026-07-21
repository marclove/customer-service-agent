from pydantic import BaseModel

from gamelan import ToolSource

from csagent.deps import Deps
from csagent.models import Case, Citation


class SearchArgs(BaseModel):
    query: str


class LookupOrderArgs(BaseModel):
    order_id: str | None = None


def build_tool_source(case: Case, deps: Deps, trace: list[dict], evidence: list[Citation]) -> ToolSource:
    """Tools bound to THIS case. Identity comes from case.customer_email —
    the LLM never supplies it (PRD §5 injection firewall)."""
    tools = ToolSource()

    def next_marker() -> str:
        return f"[{len(evidence) + 1}]"

    @tools.tool("search_kb", "Search Aurelia Home policies, FAQs, and guides")
    async def search_kb(args: SearchArgs) -> str:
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
