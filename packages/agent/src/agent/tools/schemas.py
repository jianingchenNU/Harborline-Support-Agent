"""The worker's view of commerce-mcp's tool input schemas (M5.2 part 2a, worker liveness).

Orchestrator decision (changelog v1.1.16 follow-up): "the worker reads the commerce-mcp tool
schemas at start-up; when they are missing then (commerce-mcp down at that moment) a later job
re-reads them before its run instead of every SOP ending `erp_unavailable` until restart; still
`erp_unavailable` if commerce-mcp is down at job time."

`ToolSchemas(fetch).get()` returns the schemas of the first fetch that gave a mapping and never
fetches again; until then every `get()` fetches once more. A fetch that returns None or raises
means "not known": `get()` returns None and never raises (cancellation is not swallowed).
Concurrent `get()` calls while nothing is known share one fetch.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from common.logging import get_logger

Schemas = Mapping[str, Mapping[str, Any]]
Fetch = Callable[[], Awaitable[Schemas | None]]

_log = get_logger(__name__)


class ToolSchemas:
    def __init__(self, fetch: Fetch) -> None:
        self._fetch = fetch
        self._known: Schemas | None = None
        self._inflight: asyncio.Future[Schemas | None] | None = None

    @property
    def known(self) -> Schemas | None:
        """The cached schemas, without fetching."""
        return self._known

    async def get(self) -> Schemas | None:
        if self._known is not None:
            return self._known
        if self._inflight is None:
            self._inflight = asyncio.ensure_future(self._attempt())
        inflight = self._inflight
        try:
            return await asyncio.shield(inflight)
        finally:
            if inflight.done() and self._inflight is inflight:
                self._inflight = None

    async def _attempt(self) -> Schemas | None:
        try:
            schemas = await self._fetch()
        except asyncio.CancelledError:
            raise
        except Exception as err:
            _log.warning("mcp_tool_schemas_unavailable", error=type(err).__name__)
            return None
        if schemas is not None:
            self._known = schemas
        return schemas


__all__ = ["Fetch", "Schemas", "ToolSchemas"]
