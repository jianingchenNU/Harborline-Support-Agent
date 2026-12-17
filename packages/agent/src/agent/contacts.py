"""Contact lookup for sender verification (M3.3).

The worker finds the buyer contact of a sender address through commerce-mcp's
`find_contact_by_email`. That tool carries no account data and needs no acting buyer, so the
call has no `_meta` at all. Everything that is not a clean answer fails closed as `Unavailable`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Protocol, cast

from common.errors import Unavailable
from guards.sender import ContactInfo

FIND_CONTACT_TOOL = "find_contact_by_email"
NOT_FOUND = "NotFound"

# `call_tool(name, arguments)` -> the MCP SDK's CallToolResult (anything with `is_error` and
# `structured_content`).
CallTool = Callable[[str, dict[str, Any]], Awaitable[Any]]


class ContactLookup(Protocol):
    async def find_by_email(self, address: str) -> ContactInfo | None:
        """The contact with exactly this address, None when there is none; raises
        `Unavailable` when the answer cannot be obtained. `ContactInfo.email` is the address
        stored for the contact, not `address`."""
        ...


def _mapping(value: object) -> dict[str, Any] | None:
    return cast(dict[str, Any], value) if isinstance(value, dict) else None


class McpContactLookup:
    """ContactLookup over an MCP `call_tool` function."""

    def __init__(self, call_tool: CallTool) -> None:
        self._call_tool = call_tool

    async def find_by_email(self, address: str) -> ContactInfo | None:
        try:
            result = await self._call_tool(FIND_CONTACT_TOOL, {"email": address})
        except Unavailable:
            raise
        except Exception as err:
            raise Unavailable(
                "contact lookup failed", details={"error": type(err).__name__}
            ) from err

        is_error: object = getattr(result, "is_error", None)
        content = _mapping(getattr(result, "structured_content", None))
        if is_error is True:
            error = _mapping(content.get("error")) if content is not None else None
            error_type: object = error.get("type") if error is not None else None
            if error_type == NOT_FOUND:
                return None
            raise Unavailable(
                "contact lookup was refused",
                details={"error_type": error_type if isinstance(error_type, str) else None},
            )
        if is_error is not False or content is None:
            raise Unavailable("contact lookup gave no usable answer")

        contact_id, buyer_id, verified, email = (
            content.get("contact_id"),
            content.get("buyer_id"),
            content.get("verified"),
            content.get("email"),
        )
        if (
            not isinstance(contact_id, str)
            or not contact_id
            or not isinstance(buyer_id, str)
            or not buyer_id
            or not isinstance(verified, bool)
            or not isinstance(email, str)
            or not email.strip()
        ):
            raise Unavailable("contact lookup gave an incomplete contact")
        # The email is the address STORED for the contact, as the tool returned it, never the
        # query: `verify_sender` compares it with the sender address (contact_mismatch).
        return ContactInfo(contact_id=contact_id, buyer_id=buyer_id, email=email, verified=verified)


__all__ = ["FIND_CONTACT_TOOL", "CallTool", "ContactLookup", "McpContactLookup"]
