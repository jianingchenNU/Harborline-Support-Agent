"""The commerce-mcp MCP server (contracts/mcp-tools.md).

`build_server(Deps(erp, logistics, store, keys, policies, clock))` returns an `MCPServer`
(mcp 2.3.0) with the fourteen read tools (R0) and the eight write tools (R1-R3, `writes.py`).
Before returning it runs the startup guards `check_tool_names` (a registered tool that is in
`FORBIDDEN_TOOLS` or not in `ALLOWED_TOOLS`) and `check_auto_execute` (an auto-execution
allowlist entry that is not a write tool): either makes it raise, so the server does not start.
`CommerceMCPServer.call_tool` is the single choke point every `tools/call` passes through:

* failures become the typed error envelope (`commerce_mcp.errors`): known errors keep their
  type, argument-schema failures become `ValidationError` (field names only), crashes become a
  generic internal error and are logged here with their traceback, never sent to the caller;
* each call logs exactly one `mcp.tool_call` event: tool, outcome (`ok` or the error type),
  acting buyer id, ticket id (writes carry one), duration. Arguments, results and approval
  tokens are never logged (constitution IX). Writes also append to `mcp.write_audit`.
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from typing import Any

import structlog
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, InputRequiredResult

from commerce_mcp.deps import Deps
from commerce_mcp.errors import classify, error_result
from commerce_mcp.tools.read import acting_buyer_from_meta, read_tools
from commerce_mcp.writes import TIERS, ticket_from_meta, write_tools

SERVER_NAME = "commerce-mcp"

# contracts/mcp-tools.md "Explicitly absent capabilities": these must never be registered.
FORBIDDEN_TOOLS: frozenset[str] = frozenset(
    {
        "change_company_bank_details",
        "change_contact_email",
        "create_buyer",
        "raw_sql",
        "apply_discount",
    }
)

# The contract's 15 read (R0) + 8 write tools. Adding a tool means updating this set,
# contracts/mcp-tools.md and, for a write, the AGENTS.md write-tool rules.
ALLOWED_TOOLS: frozenset[str] = frozenset(
    {
        # read (R0)
        "find_contact_by_email",
        "get_buyer_profile",
        "list_orders",
        "get_order",
        "get_shipment_tracking",
        "get_invoice",
        "list_documents",
        "get_product",
        "search_products",
        "get_claims",
        "get_refund_history",
        "get_fx_rate",
        "get_auto_approved_total",  # M6.1c: called by the worker's code, never offered to a model
        "get_known_contact_domains",  # M6.2a: code-only too (the look-alike check's known domains)
        "get_reference_scope",  # M6.1: code-only (own / other / none of an order reference)
        # write (R1-R3)
        "send_document",
        "create_claim",
        "request_order_change",
        "cancel_order",
        "create_rma",
        "update_contact",
        "issue_credit_note",
        "issue_refund",
    }
)

log = structlog.get_logger("commerce_mcp")


class CommerceMCPServer(MCPServer[Any]):
    async def call_tool(
        self, name: str, arguments: dict[str, Any], context: Context[Any, Any] | None = None
    ) -> CallToolResult | InputRequiredResult:
        started = time.perf_counter()
        meta = _meta(context)
        buyer = acting_buyer_from_meta(meta)
        outcome = "ok"
        try:
            result = await super().call_tool(name, arguments, context)
        except ToolError as exc:
            error, unexpected = classify(exc)
            if unexpected:
                log.error(
                    "mcp.tool_unexpected_error",
                    tool=name,
                    exc_info=exc.__cause__ or exc,
                )
            outcome = error.type
            result = error_result(error)
        log.info(
            "mcp.tool_call",
            tool=name,
            outcome=outcome,
            acting_buyer_id=buyer,
            ticket_id=ticket_from_meta(meta),
            duration_ms=round((time.perf_counter() - started) * 1000, 1),
        )
        return result


def _meta(context: Context[Any, Any] | None) -> object:
    if context is None:
        return None
    try:
        return context.request_context.meta
    except ValueError:  # no request (direct in-process call)
        return None


def check_tool_names(names: Iterable[str]) -> None:
    """Startup guard: refuse any forbidden tool or any tool outside `ALLOWED_TOOLS`."""
    names = list(names)
    forbidden = sorted({n for n in names if n in FORBIDDEN_TOOLS})
    unknown = sorted({n for n in names if n not in ALLOWED_TOOLS and n not in FORBIDDEN_TOOLS})
    if forbidden or unknown:
        parts: list[str] = []
        if forbidden:
            parts.append(f"forbidden tools registered: {forbidden!r}")
        if unknown:
            parts.append(f"tools outside the allow-list registered: {unknown!r}")
        raise RuntimeError("commerce-mcp refuses to start: " + "; ".join(parts))


def check_auto_execute(names: Iterable[str]) -> None:
    """Startup guard (M2 gate G9): the auto-execution allowlist may only name write tools."""
    unknown = sorted({n for n in names if n not in TIERS}, key=repr)
    if unknown:
        raise RuntimeError(
            "commerce-mcp refuses to start: MCP_AUTO_EXECUTE_ACTIONS names unknown write tools "
            f"{unknown!r}"
        )


def build_server(deps: Deps) -> CommerceMCPServer:
    check_auto_execute(deps.auto_execute)
    tools = [*read_tools(deps), *write_tools(deps)]
    check_tool_names(t.name for t in tools)
    return CommerceMCPServer(
        name=SERVER_NAME,
        instructions=(
            "Harborline commerce tools. Buyer-scoped tools need _meta.acting_buyer_id; "
            "write tools also need _meta.ticket_id and an idempotency_key; R2/R3 writes need "
            "an approval_token unless the server-side policy auto-approves AND the operator "
            "allowlisted the tool for auto execution. "
            "Errors are {error: {type, message, retryable, details}}."
        ),
        tools=tools,
    )


__all__ = [
    "ALLOWED_TOOLS",
    "FORBIDDEN_TOOLS",
    "SERVER_NAME",
    "CommerceMCPServer",
    "Deps",
    "build_server",
    "check_auto_execute",
    "check_tool_names",
]
