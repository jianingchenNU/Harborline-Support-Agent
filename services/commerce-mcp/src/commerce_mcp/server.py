"""The commerce-mcp MCP server (contracts/mcp-tools.md).

`build_server(Deps(erp, logistics, store, keys, policies, clock))` returns an `MCPServer`
(mcp 2.3.0) with the twelve read tools (R0) and the eight write tools (R1-R3, `writes.py`).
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
from typing import Any

import structlog
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, InputRequiredResult

from commerce_mcp.deps import Deps
from commerce_mcp.errors import classify, error_result
from commerce_mcp.tools.read import acting_buyer_from_meta, read_tools
from commerce_mcp.writes import ticket_from_meta, write_tools

SERVER_NAME = "commerce-mcp"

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


def build_server(deps: Deps) -> CommerceMCPServer:
    return CommerceMCPServer(
        name=SERVER_NAME,
        instructions=(
            "Harborline commerce tools. Buyer-scoped tools need _meta.acting_buyer_id; "
            "write tools also need _meta.ticket_id and an idempotency_key; R2/R3 writes need "
            "an approval_token unless the server-side policy auto-approves. "
            "Errors are {error: {type, message, retryable, details}}."
        ),
        tools=[*read_tools(deps), *write_tools(deps)],
    )


__all__ = ["SERVER_NAME", "CommerceMCPServer", "Deps", "build_server"]
