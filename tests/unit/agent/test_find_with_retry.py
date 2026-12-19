# ruff: noqa: PT018
"""`agent.contacts.find_with_retry` (M5.2 part 2a): the contact lookup of `identify_sender`.

Owner ruling 2026-12-17 (M3 merge) and changelog v1.1.15: "contact lookup outage on a threaded
reply: 3 retries with backoff (1, 2, 4 s)". Interface fixed for the implementer, in
`agent.contacts`:

    LOOKUP_RETRY_DELAYS_S: tuple[float, ...] == (1.0, 2.0, 4.0)

    async def find_with_retry(
        lookup: ContactLookup, address: str, *,
        sleep: Callable[[float], Awaitable[None]],
        delays: Sequence[float] = LOOKUP_RETRY_DELAYS_S,
    ) -> ContactInfo | None

It calls `lookup.find_by_email(address)`; on `common.errors.Unavailable` it awaits
`sleep(delays[i])` and tries again, `len(delays) + 1` attempts in all, and raises the LAST
`Unavailable` when every attempt failed (no sleep after the last one). Any answer (a contact or
None) is returned at once. Any other exception propagates at once, unretried.
"""

from __future__ import annotations

import asyncio
import importlib
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from common.errors import Unavailable

ADDRESS = "anna.berg@nordhavn.example"


def contacts_mod() -> Any:
    return importlib.import_module("agent.contacts")


class Scripted:
    """Raises `Unavailable` for its first `failures` calls, then answers `answer`."""

    def __init__(self, failures: int, answer: object = "contact", error: Exception | None = None):
        self.failures, self.answer, self.error = failures, answer, error
        self.calls: list[str] = []

    async def find_by_email(self, address: str) -> Any:
        self.calls.append(address)
        if self.error is not None:
            raise self.error
        if len(self.calls) <= self.failures:
            raise Unavailable(f"down #{len(self.calls)}")
        return self.answer


class Sleeps:
    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


def test_the_delays_are_1_2_4_seconds() -> None:
    assert tuple(contacts_mod().LOOKUP_RETRY_DELAYS_S) == (1.0, 2.0, 4.0)


async def test_four_attempts_then_the_last_unavailable() -> None:
    lookup, sleeps = Scripted(failures=99), Sleeps()
    with pytest.raises(Unavailable) as raised:
        await contacts_mod().find_with_retry(lookup, ADDRESS, sleep=sleeps)
    assert len(lookup.calls) == 4 and sleeps.delays == [1.0, 2.0, 4.0]
    assert "#4" in str(raised.value)  # the error of the last attempt


async def test_an_answer_of_none_is_final_and_not_retried() -> None:
    lookup, sleeps = Scripted(failures=0, answer=None), Sleeps()
    assert await contacts_mod().find_with_retry(lookup, ADDRESS, sleep=sleeps) is None
    assert lookup.calls == [ADDRESS] and sleeps.delays == []


async def test_another_exception_propagates_at_once() -> None:
    lookup, sleeps = Scripted(failures=0, error=ValueError("bug")), Sleeps()
    with pytest.raises(ValueError, match="bug"):
        await contacts_mod().find_with_retry(lookup, ADDRESS, sleep=sleeps)
    assert len(lookup.calls) == 1 and sleeps.delays == []


@given(failures=st.integers(min_value=0, max_value=8))
def test_property_attempts_and_waits_follow_the_delays(failures: int) -> None:
    async def scenario() -> None:
        lookup, sleeps = Scripted(failures=failures), Sleeps()
        delays = tuple(contacts_mod().LOOKUP_RETRY_DELAYS_S)
        call = contacts_mod().find_with_retry(lookup, ADDRESS, sleep=sleeps)
        if failures <= len(delays):
            assert await call == "contact"
            assert len(lookup.calls) == failures + 1
            assert sleeps.delays == list(delays[:failures])
        else:
            with pytest.raises(Unavailable):
                await call
            assert len(lookup.calls) == len(delays) + 1
            assert sleeps.delays == list(delays)

    asyncio.run(scenario())


@given(
    delays=st.lists(st.floats(min_value=0, max_value=60, allow_nan=False), max_size=6),
    failures=st.integers(min_value=0, max_value=10),
)
def test_property_custom_delays_give_len_plus_one_attempts(
    delays: list[float], failures: int
) -> None:
    async def scenario() -> None:
        lookup, sleeps = Scripted(failures=failures), Sleeps()
        call = contacts_mod().find_with_retry(lookup, ADDRESS, sleep=sleeps, delays=delays)
        if failures <= len(delays):
            assert await call == "contact"
            assert len(lookup.calls) == failures + 1 and sleeps.delays == delays[:failures]
        else:
            with pytest.raises(Unavailable):
                await call
            assert len(lookup.calls) == len(delays) + 1 and sleeps.delays == delays

    asyncio.run(scenario())
