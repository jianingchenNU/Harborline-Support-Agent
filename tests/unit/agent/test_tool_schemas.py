"""`agent.tools.schemas.ToolSchemas` (M5.2 part 2a): the worker's cached, self-healing view of
commerce-mcp's tool schemas.

Orchestrator decision (worker liveness): the worker reads the commerce-mcp tool schemas at
start-up; when they are missing then (commerce-mcp down at that moment) a later job re-reads
them before its run, instead of every SOP ending `erp_unavailable` until the worker restarts.

Interface fixed for the implementer, in `agent.tools.schemas`:

    class ToolSchemas:
        def __init__(self, fetch: Callable[[], Awaitable[Mapping[str, Mapping[str, Any]] | None]])
        async def get(self) -> Mapping[str, Mapping[str, Any]] | None

`get()` returns the cached schemas once a fetch has given a mapping (never fetches again);
until then each `get()` calls `fetch()` again. `fetch` returning None or raising any exception
means "not known": `get()` returns None (never raises) and the next `get()` fetches again.
Concurrent `get()` calls while nothing is cached share ONE fetch.
"""

from __future__ import annotations

import asyncio
import importlib
from collections.abc import Mapping
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

SCHEMAS: dict[str, dict[str, Any]] = {"get_order": {"type": "object", "properties": {}}}


def make(fetch: Any) -> Any:
    return importlib.import_module("agent.tools.schemas").ToolSchemas(fetch)


class Fetch:
    """Answers the scripted outcomes in order (a mapping, None, or an exception to raise);
    the last outcome repeats."""

    def __init__(self, *outcomes: Mapping[str, Any] | BaseException | None) -> None:
        self.outcomes = list(outcomes)
        self.calls = 0

    async def __call__(self) -> Mapping[str, Any] | None:
        outcome = self.outcomes[min(self.calls, len(self.outcomes) - 1)]
        self.calls += 1
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


async def test_known_schemas_are_fetched_once() -> None:
    fetch = Fetch(SCHEMAS)
    schemas = make(fetch)
    assert await schemas.get() == SCHEMAS
    assert await schemas.get() == SCHEMAS
    assert fetch.calls == 1


async def test_missing_schemas_are_read_again_by_the_next_get() -> None:
    fetch = Fetch(None, None, SCHEMAS)
    schemas = make(fetch)
    assert await schemas.get() is None
    assert await schemas.get() is None
    assert await schemas.get() == SCHEMAS  # commerce-mcp is back
    assert await schemas.get() == SCHEMAS
    assert fetch.calls == 3


async def test_a_failing_fetch_is_not_known_and_never_raises() -> None:
    fetch = Fetch(RuntimeError("connection refused"), OSError("reset"), SCHEMAS)
    schemas = make(fetch)
    assert await schemas.get() is None
    assert await schemas.get() is None
    assert await schemas.get() == SCHEMAS
    assert fetch.calls == 3


async def test_a_cancelled_fetch_is_not_swallowed() -> None:
    schemas = make(Fetch(asyncio.CancelledError()))
    with pytest.raises(asyncio.CancelledError):
        await schemas.get()


async def test_concurrent_gets_share_one_fetch() -> None:
    release = asyncio.Event()
    calls = 0

    async def slow() -> Mapping[str, Any] | None:
        nonlocal calls
        calls += 1
        await release.wait()
        return SCHEMAS

    schemas = make(slow)
    tasks = [asyncio.create_task(schemas.get()) for _ in range(5)]
    await asyncio.sleep(0.01)
    release.set()
    assert [await t for t in tasks] == [SCHEMAS] * 5
    assert calls == 1


outcome = st.one_of(
    st.none(),
    st.just(SCHEMAS),
    st.builds(RuntimeError, st.text(max_size=5)),
)


@given(outcomes=st.lists(outcome, min_size=1, max_size=8), gets=st.integers(1, 12))
def test_property_fetches_stop_at_the_first_success(outcomes: list[Any], gets: int) -> None:
    async def scenario() -> None:
        fetch = Fetch(*outcomes)
        schemas = make(fetch)
        first_ok = next((i for i, o in enumerate(outcomes) if o is SCHEMAS), None)
        for n in range(gets):
            got = await schemas.get()
            if first_ok is not None and n >= first_ok:
                assert got == SCHEMAS
            else:
                assert got is None
        expected = gets if first_ok is None else min(gets, first_ok + 1)
        assert fetch.calls == expected  # one fetch per get until the first success, then none

    asyncio.run(scenario())
