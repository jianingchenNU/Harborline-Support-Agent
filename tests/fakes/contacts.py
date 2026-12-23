"""Fake `agent.contacts.ContactLookup` for the graph tests (M3.3).

`ContactInfo` comes from `guards.sender`, imported on use so this module loads before the
implementation exists.
"""

from __future__ import annotations

import importlib
import uuid
from collections.abc import Mapping
from typing import Any

ANNA = "anna.berg@nordhavn.example"
ANNA_CONTACT = "C-10421-3"
BUYER_A = "B-10421"
BUYER_B = "B-20977"
UNVERIFIED = "someone@elsewhere.example"  # contact of B-10421, verified=false
OTHER_BUYER_CONTACT = "lars.holm@kystbo.example"  # verified contact of B-20977

# address -> (contact_id, buyer_id, verified)
DEFAULT_CONTACTS: dict[str, tuple[str, str, bool]] = {
    ANNA: (ANNA_CONTACT, BUYER_A, True),
    UNVERIFIED: ("C-10421-2", BUYER_A, False),
    OTHER_BUYER_CONTACT: ("C-20977-1", BUYER_B, True),
}


def fresh_address() -> str:
    """M6.3: a verified-contact address of buyer B-10421 that belongs to ONE test (the reply rate
    limit counts per recipient over 24 hours of committed rows: a shared address would let one
    test's replies hold another's). Same domain as Anna, so every domain rule is unchanged."""
    return f"anna.berg.{uuid.uuid4().hex[:10]}@nordhavn.example"


def contacts_for(address: str) -> dict[str, tuple[str, str, bool]]:
    """`DEFAULT_CONTACTS` with Anna's entry (same contact id, buyer and verification) moved to
    `address`."""
    rest = {k: v for k, v in DEFAULT_CONTACTS.items() if k != ANNA}
    return {address: DEFAULT_CONTACTS[ANNA], **rest}


class FakeContactLookup:
    """Records every address it was asked for; `error` makes every call raise it."""

    def __init__(
        self,
        contacts: Mapping[str, tuple[str, str, bool]] | None = None,
        *,
        error: Exception | None = None,
    ) -> None:
        self.contacts = dict(DEFAULT_CONTACTS if contacts is None else contacts)
        self.error = error
        self.calls: list[str] = []
        self.domain_calls = 0
        self.domain_error: Exception | None = None  # M6.2a: `known_domains` raises it

    async def find_by_email(self, address: str) -> Any:
        self.calls.append(address)
        if self.error is not None:
            raise self.error
        found = self.contacts.get(address.lower())
        if found is None:
            return None
        contact_id, buyer_id, verified = found
        info_cls: Any = importlib.import_module("guards.sender").ContactInfo
        return info_cls(contact_id=contact_id, buyer_id=buyer_id, email=address, verified=verified)

    async def known_domains(self) -> frozenset[str]:
        """M6.2a: the registrable domains of every contact known, verified or not (the
        `ContactLookup.known_domains()` port method the lookalike check reads). The fakes use
        plain `name.example` hosts, so the registrable domain is the last two labels."""
        self.domain_calls += 1
        if self.domain_error is not None:
            raise self.domain_error
        return frozenset(
            ".".join(a.rsplit("@", 1)[-1].lower().split(".")[-2:]) for a in self.contacts
        )
