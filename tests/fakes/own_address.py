"""A test that sends mail uses its OWN verified-contact address (owner rule 2026-12-21).

The reply rate limit counts committed rows per recipient over 24 hours; a shared address (Anna's)
would carry the replies of other runs. `use(intake)` gives the running test a fresh address of
Anna's contact (same buyer, same domain) and makes the default lookup of `IntakeEnv.process` know
it; `build_eml` is `fakes.eml.build_eml` with Anna's shared address replaced by it.
"""

from __future__ import annotations

from typing import Any

from fakes.contacts import ANNA, fresh_address
from fakes.eml import build_eml as _build_eml

_OWN: list[str] = []


def use(intake: Any) -> str:
    """Call from an autouse fixture: one address per test."""
    _OWN[:] = [fresh_address()]
    intake.own_address = _OWN[0]
    return _OWN[0]


def own() -> str:
    return _OWN[0]


def load_eml(name: str) -> bytes:
    """A fixture mail with Anna's shared address replaced by this test's own."""
    from fakes.eml import load_eml as _load

    return _load(name).replace(ANNA.encode(), _OWN[0].encode())


def build_eml(**kw: Any) -> bytes:
    if kw.get("sender", ANNA) == ANNA:
        kw["sender"] = _OWN[0]
    return _build_eml(**kw)


__all__ = ["build_eml", "load_eml", "own", "use"]
