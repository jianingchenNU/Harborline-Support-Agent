"""Read tool calls made BY CODE, never proposed by a model (m5b-plan §4.7 D-OVERPAY: `sop_decide`
reads `get_invoice` for a REF-01 overpayment). Through `McpToolCaller` (the only `_meta`
builder), allowlisted to the one tool, with the gather loop's timeout. The caller renews the
lease first and holds no transaction open (M5a rule)."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from agent.deps import GraphDeps
from agent.sop.call_tool import TOOL_TIMEOUT_S, _read_result  # pyright: ignore[reportPrivateUsage]
from agent.tools.mcp_caller import McpToolCaller, ProposedToolCall, run_identity_from_state
from common.logging import get_logger

_log = get_logger(__name__)


class CodeReadFailed(Exception):
    """A code-built read gave no typed result (the tool name only)."""


async def _not_configured(name: str, arguments: dict[str, Any], *, meta: Any) -> Any:
    raise CodeReadFailed(name)


async def read_tool(
    deps: GraphDeps, state: Mapping[str, Any], name: str, arguments: dict[str, Any]
) -> Any:
    """The structured result of one read; `CodeReadFailed` for any failure."""
    caller = McpToolCaller(
        deps.mcp_call_tool or _not_configured,
        identity=run_identity_from_state(state),
        tool_schemas=deps.mcp_tool_schemas or {},
        allowed=frozenset({name}),
    )
    try:
        result = await asyncio.wait_for(
            caller.call(ProposedToolCall(name=name, arguments=arguments)), timeout=TOOL_TIMEOUT_S
        )
    except Exception as err:  # transport, timeout, refusal
        _log.warning("code_read_failed", tool=name, error=type(err).__name__)
        raise CodeReadFailed(name) from None
    outcome = _read_result(result)
    if outcome.outcome != "ok":
        _log.warning("code_read_failed", tool=name, error=outcome.error_type)
        raise CodeReadFailed(name)
    return outcome.content


__all__ = ["CodeReadFailed", "read_tool"]
