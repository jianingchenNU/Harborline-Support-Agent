"""Contact lookup for sender verification (M3.3).

The worker finds the buyer contact of a sender address through commerce-mcp's
`find_contact_by_email`. That tool carries no account data and needs no acting buyer, so the
call has no `_meta` at all. Everything that is not a clean answer fails closed as `Unavailable`.

`KnownDomains` (M6.2a): the optional port method `known_domains()` of a contact lookup, the
registrable domains of every buyer's verified contacts, which the look-alike check of
`identify_sender` compares a sender's domain with (`guards.lookalike`). `McpContactLookup` reads
them with ONE call of commerce-mcp's code-only read tool `get_known_contact_domains` (no
arguments, no `_meta`). A lookup without it, or one whose answer fails, gives no look-alike flag;
the run goes on.

`find_with_retry` (M5.2): owner ruling 2026-12-17 at the M3 merge (tasks.md M5.2 note): "a
contact-lookup outage on a threaded reply is retried with backoff; if it still fails the message
is flagged `lookup_unavailable`, not `unverified_reply`"; changelog v1.1.15: "3 retries with
backoff (1, 2, 4 s)". The caller (`identify_sender`) holds no row lock and no open transaction
while it runs (M5.1b): neither across an attempt nor across a wait.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Protocol, cast, runtime_checkable

from common.errors import Unavailable
from guards.sender import ContactInfo

FIND_CONTACT_TOOL = "find_contact_by_email"
KNOWN_DOMAINS_TOOL = "get_known_contact_domains"
# Waits before retries 1, 2 and 3 of a lookup that is `Unavailable` (4 attempts in all).
LOOKUP_RETRY_DELAYS_S: tuple[float, ...] = (1.0, 2.0, 4.0)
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


@runtime_checkable
class KnownDomains(Protocol):
    async def known_domains(self) -> frozenset[str]:
        """The registrable domains of every known contact of any buyer, verified or not;
        raises (e.g. `Unavailable`) when the answer cannot be obtained."""
        ...


Sleep = Callable[[float], Awaitable[None]]


async def find_with_retry(
    lookup: ContactLookup,
    address: str,
    *,
    sleep: Sleep,
    delays: Sequence[float] = LOOKUP_RETRY_DELAYS_S,
) -> ContactInfo | None:
    """`lookup.find_by_email(address)`, tried `len(delays) + 1` times while it is `Unavailable`.

    Before retry i the caller's `sleep(delays[i])` is awaited; there is no wait after the last
    attempt, whose `Unavailable` is raised. An answer (a contact, or None: no such contact) is
    final at once; any other exception propagates at once, unretried."""
    attempt = 0
    while True:
        try:
            return await lookup.find_by_email(address)
        except Unavailable:
            if attempt >= len(delays):
                raise
        await sleep(delays[attempt])
        attempt += 1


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

    async def known_domains(self) -> frozenset[str]:
        """The lower-cased `domains` of `get_known_contact_domains` (an empty list is an answer);
        an error result, a failing transport or any malformed answer is `Unavailable`."""
        try:
            result = await self._call_tool(KNOWN_DOMAINS_TOOL, {})
        except Unavailable:
            raise
        except Exception as err:
            raise Unavailable(
                "contact-domain list failed", details={"error": type(err).__name__}
            ) from err
        content = _mapping(getattr(result, "structured_content", None))
        if getattr(result, "is_error", None) is not False or content is None:
            raise Unavailable("contact-domain list gave no usable answer")
        domains: object = content.get("domains")
        if not isinstance(domains, list):
            raise Unavailable("contact-domain list is not a list")
        found: set[str] = set()
        for domain in cast(list[object], domains):
            if not isinstance(domain, str) or not domain.strip():
                raise Unavailable("contact-domain list has an unusable entry")
            found.add(domain.strip().lower())
        return frozenset(found)


__all__ = [
    "FIND_CONTACT_TOOL",
    "KNOWN_DOMAINS_TOOL",
    "LOOKUP_RETRY_DELAYS_S",
    "CallTool",
    "ContactLookup",
    "KnownDomains",
    "McpContactLookup",
    "Sleep",
    "find_with_retry",
]
