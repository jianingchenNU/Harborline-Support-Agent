"""Photo evidence of a ticket (M3.8): how many distinct damage photos the acting buyer sent.

The claim decision asks a `PhotoEvidenceReader` with the ticket id and the acting buyer id of the
call's `_meta` (never with tool arguments). `PgPhotoEvidenceReader` reads the view
`ticket_photo_evidence` of the agent database (contract: contracts/mcp-tools.md "Photo evidence
view"), the only object outside schema `mcp` that the runtime role `mcp_app` may read, with one
read-only SELECT. It fails closed: a ticket id that is not a UUID, an unknown ticket, a ticket of
another buyer and any error (connection, permission, timeout) count 0 and never raise. An error
is logged once with its class only; the message could carry connection details.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Mapping
from typing import Protocol

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

log = structlog.get_logger("commerce_mcp")

READ_TIMEOUT_S = 5.0

_COUNT = text(
    "SELECT count(DISTINCT sha256) FROM app.ticket_photo_evidence"
    " WHERE ticket_id = :ticket_id AND buyer_id = :buyer_id"
)


class PhotoEvidenceReader(Protocol):
    async def count(self, *, ticket_id: str, acting_buyer_id: str) -> int:
        """Distinct damage photos of the ticket, counted only for the ticket's own buyer."""
        ...


class NoPhotoEvidenceReader:
    """The default of `Deps`: no agent database, so no photo is ever counted."""

    async def count(self, *, ticket_id: str, acting_buyer_id: str) -> int:
        return 0


class FakePhotoEvidenceReader:
    """In-memory reader for tests: counts keyed by (ticket id, acting buyer id); others 0."""

    def __init__(self, counts: Mapping[tuple[str, str], int] | None = None) -> None:
        self._counts = dict(counts or {})

    async def count(self, *, ticket_id: str, acting_buyer_id: str) -> int:
        return self._counts.get((ticket_id, acting_buyer_id), 0)


def _ticket_uuid(ticket_id: str) -> uuid.UUID | None:
    """The canonical 8-4-4-4-12 form only; a ticket ref such as HL-#100231 is not an id."""
    try:
        parsed = uuid.UUID(ticket_id)
    except (ValueError, TypeError, AttributeError):
        return None
    return parsed if str(parsed) == ticket_id.lower() else None


class PgPhotoEvidenceReader:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def count(self, *, ticket_id: str, acting_buyer_id: str) -> int:
        try:
            ticket = _ticket_uuid(ticket_id)
            if ticket is None or not acting_buyer_id:
                return 0
            async with asyncio.timeout(READ_TIMEOUT_S):
                async with self._engine.connect() as connection:
                    result = await connection.execute(
                        _COUNT, {"ticket_id": ticket, "buyer_id": acting_buyer_id}
                    )
                    value: object = result.scalar_one()
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                return 0
            return value
        except Exception as exc:
            log.warning("photo_evidence_read_failed", error_type=type(exc).__name__)
            return 0


__all__ = [
    "READ_TIMEOUT_S",
    "FakePhotoEvidenceReader",
    "NoPhotoEvidenceReader",
    "PgPhotoEvidenceReader",
    "PhotoEvidenceReader",
]
