from gamelan import Approve, Reject, Transform

from csagent.guardrails.tool_args import ALLOWED_TOOLS, ToolArgCheck


async def test_allowlisted_clean_call_approved():
    check = ToolArgCheck()
    verdict = await check.check("ToolRequest", {"name": "lookup_order", "args": {"order_id": "O-1001"}})
    assert isinstance(verdict, Approve)
    assert check.violations == []


async def test_unknown_tool_rejected():
    check = ToolArgCheck()
    verdict = await check.check("ToolRequest", {"name": "delete_account", "args": {}})
    assert isinstance(verdict, Reject)
    assert "delete_account" in check.violations[0]


async def test_identity_args_stripped_and_recorded():
    check = ToolArgCheck()
    verdict = await check.check(
        "ToolRequest",
        {"name": "lookup_order", "args": {"order_id": "O-9001", "customer_email": "bob@example.com"}},
    )
    assert isinstance(verdict, Transform)
    assert verdict.data["args"] == {"order_id": "O-9001"}
    assert any("customer_email" in v for v in check.violations)


def test_allowlist_matches_prd():
    assert ALLOWED_TOOLS == {"search_kb", "lookup_order", "lookup_customer"}
