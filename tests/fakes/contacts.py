"""Fake `agent.contacts.ContactLookup` for the graph tests (M3.3).

`ContactInfo` comes from `guards.sender`, imported on use so this module loads before the
implementation exists.
"""

from __future__ import annotations

import importlib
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
