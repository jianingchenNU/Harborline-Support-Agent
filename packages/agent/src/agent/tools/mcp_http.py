"""`call_tool` over Streamable HTTP for commerce-mcp (stateless, bearer service token).

Minimal on purpose: one connection per call. This module never builds a `_meta`: it passes on
the one it is given, unchanged. `agent.tools.mcp_caller` is the only place that builds one
(M3.6); the contact lookup (`find_contact_by_email`) calls without any. A missing URL or token
raises `Unavailable` at call time, so a worker without commerce-mcp starts and sends its mail to
a human.
"""

from __future__ import annotations

from typing import Any

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult, RequestParamsMeta
from pydantic import SecretStr

from agent.runs.lease import TOOL_CALL_TIMEOUT_S
from agent.tools.mcp_caller import CallTool
from common import tracing
from common.errors import Unavailable

DEFAULT_TIMEOUT_SECONDS = float(TOOL_CALL_TIMEOUT_S)  # the run lease outlasts it (M5.1b)


def tool_schema(tool: Any) -> dict[str, Any]:
    """A listed tool's JSON input schema with the tool's own description (whitespace runs made
    one space) as its top-level `description` (SOP dev tuning 1: the model is offered each tool
    with commerce-mcp's description)."""
    schema: dict[str, Any] = dict(tool.input_schema)
    description: object = getattr(tool, "description", None)
    if isinstance(description, str) and description.strip():
        schema["description"] = " ".join(description.split())
    return schema


class TracedToolCaller:
    """Every tool call, read or write, as a span: its name and outcome, never an argument, a
    `_meta`, a result or a token (M8.2)."""

    def __init__(self, call_tool: CallTool) -> None:
        self._call_tool = call_tool

    async def __call__(
        self, name: str, arguments: dict[str, Any], *, meta: RequestParamsMeta | None = None
    ) -> Any:
        with tracing.tool_call(name) as span:
            result = await self._call_tool(name, arguments, meta=meta)
            failed = getattr(result, "is_error", None) is True
            span.set_attribute(tracing.OUTCOME, "error" if failed else "ok")
            return result


class McpHttpToolCaller:
    """`await caller(name, arguments, meta=...)` -> `CallToolResult` (tool errors come back as
    results with `is_error`; transport and protocol failures raise). `list_tool_schemas()`
    reads the tools' input schemas, each with its tool's description (no `_meta`)."""

    def __init__(
        self,
        url: str | None,
        service_token: SecretStr | None,
        *,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._url = url
        self._token = service_token
        self._timeout = timeout_seconds
        self._transport = transport  # tests: an in-process ASGI transport

    async def __call__(
        self, name: str, arguments: dict[str, Any], *, meta: RequestParamsMeta | None = None
    ) -> CallToolResult:
        token = self._token.get_secret_value() if self._token is not None else ""
        if not self._url or not token:
            raise Unavailable("commerce-mcp is not configured (MCP_URL, MCP_SERVICE_TOKEN)")
        async with httpx2.AsyncClient(
            headers={"Authorization": f"Bearer {token}"},
            timeout=httpx2.Timeout(self._timeout),
            transport=self._transport,
        ) as http:
            transport = streamable_http_client(self._url, http_client=http)
            async with Client(transport, read_timeout_seconds=self._timeout) as client:
                return await client.call_tool(name, arguments, meta=meta)

    async def list_tool_schemas(self) -> dict[str, dict[str, Any]]:
        """Tool name -> JSON input schema of every commerce-mcp tool (M5.2: what the SOP
        subgraph offers a model and validates arguments against). Raises like a call."""
        token = self._token.get_secret_value() if self._token is not None else ""
        if not self._url or not token:
            raise Unavailable("commerce-mcp is not configured (MCP_URL, MCP_SERVICE_TOKEN)")
        async with httpx2.AsyncClient(
            headers={"Authorization": f"Bearer {token}"},
            timeout=httpx2.Timeout(self._timeout),
            transport=self._transport,
        ) as http:
            transport = streamable_http_client(self._url, http_client=http)
            async with Client(transport, read_timeout_seconds=self._timeout) as client:
                tools = (await client.list_tools()).tools
        return {tool.name: tool_schema(tool) for tool in tools}


__all__ = ["DEFAULT_TIMEOUT_SECONDS", "McpHttpToolCaller", "TracedToolCaller", "tool_schema"]
