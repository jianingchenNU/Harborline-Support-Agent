"""One photo of a buyer, for the approval page and the ticket page (M7b.1; rest-api.md "Photos").

The type is read from the file's first bytes; the declared type and the file name are not used. A
file that is not a photo, a quarantined one and one of another ticket are all "not there". No
storage address leaves this module: not in the answer, and not in an error that is logged.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from agent.normalize.attachments import attachment_key, image_mime
from common.logging import get_logger
from common.storage import ObjectStore

_log = get_logger(__name__)

# `no-store` and `nosniff` are set for every console answer (`api.sessions.PRIVATE_HEADERS`).
IMAGE_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; sandbox",
    "Cross-Origin-Resource-Policy": "same-origin",
}
_FILE = text(
    "SELECT a.sha256 FROM app.attachments a JOIN app.messages m ON m.id = a.message_id"
    " WHERE a.id = :a AND m.ticket_id = :t AND NOT a.quarantined"
)


async def stored_key(session: AsyncSession, ticket_id: UUID, attachment_id: UUID) -> str | None:
    sha256 = await session.scalar(_FILE, {"a": attachment_id, "t": ticket_id})
    return None if sha256 is None else attachment_key(ticket_id, sha256)


async def image_response(store: ObjectStore, key: str, *, attachment_id: UUID) -> Response | None:
    """The photo; None when nothing is stored there or it is not a photo."""
    failure = None
    try:
        data = await store.get(key) if await store.exists(key) else b""
    except Exception as err:  # its text may name the storage address
        failure = type(err).__name__
        data = b""
    if failure is not None:
        _log.error("photo.storage_failed", attachment_id=str(attachment_id), error_type=failure)
        raise RuntimeError("the photo storage did not answer")
    mime = image_mime(data)
    return None if mime is None else Response(data, media_type=mime, headers=IMAGE_HEADERS)


__all__ = ["IMAGE_HEADERS", "image_response", "stored_key"]
