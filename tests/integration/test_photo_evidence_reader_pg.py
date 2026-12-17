# ruff: noqa: PT018
"""M3.8: `commerce_mcp.evidence.PgPhotoEvidenceReader` against the real view, connected as the
runtime role `mcp_app`. Assumed: `PgPhotoEvidenceReader(engine)` with
`async count(*, ticket_id: str, acting_buyer_id: str) -> int` that never raises (any error: 0 and
one log line with the error class). Needs `make up` + `make migrate` (revision 0003)."""

from __future__ import annotations

import asyncio
import importlib
import uuid
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy import text
from structlog.testing import capture_logs

from common.db import create_engine
from fakes.evidence_pg import committed_rows, mcp_app_engine, sha, uniq

pytestmark = pytest.mark.integration


def _reader_cls() -> Any:
    return importlib.import_module("commerce_mcp.evidence").PgPhotoEvidenceReader


async def test_counts_the_distinct_photos_of_the_ticket_for_its_buyer() -> None:
    buyer = f"B-ev-{uniq()}"
    mcp = mcp_app_engine()
    try:
        async with committed_rows() as rows:
            ticket = await rows.ticket(buyer)
            reader = _reader_cls()(mcp)
            assert await reader.count(ticket_id=str(ticket), acting_buyer_id=buyer) == 0
            same = sha("same")
            await rows.photo(ticket, buyer, digest=same)
            await rows.photo(ticket, buyer, digest=same)  # the same file attached twice
            assert await reader.count(ticket_id=str(ticket), acting_buyer_id=buyer) == 1
            await rows.photo(ticket, buyer)
            assert await reader.count(ticket_id=str(ticket), acting_buyer_id=buyer) == 2
            # not evidence: a spoofed reply and a cross-buyer message with new files
            await rows.photo(ticket, buyer, verified=False)
            await rows.photo(ticket, buyer, message_buyer=f"B-other-{uniq()}")
            await rows.photo(ticket, buyer, summary={"category": "document", "description": "x"})
            assert await reader.count(ticket_id=str(ticket), acting_buyer_id=buyer) == 2
    finally:
        await mcp.dispose()


async def test_another_acting_buyer_gets_zero_for_the_same_ticket() -> None:
    buyer, other = f"B-ev-{uniq()}", f"B-ev-{uniq()}"
    mcp = mcp_app_engine()
    try:
        async with committed_rows() as rows:
            ticket = await rows.ticket(buyer)
            await rows.photo(ticket, buyer)
            reader = _reader_cls()(mcp)
            assert await reader.count(ticket_id=str(ticket), acting_buyer_id=buyer) == 1
            assert await reader.count(ticket_id=str(ticket), acting_buyer_id=other) == 0
            assert await reader.count(ticket_id=str(ticket), acting_buyer_id="") == 0
            # the match is exact: no case folding of the buyer id
            assert await reader.count(ticket_id=str(ticket), acting_buyer_id=buyer.upper()) == 0
    finally:
        await mcp.dispose()


async def test_a_ticket_of_another_buyer_never_counts_for_the_acting_buyer() -> None:
    buyer, other = f"B-ev-{uniq()}", f"B-ev-{uniq()}"
    mcp = mcp_app_engine()
    try:
        async with committed_rows() as rows:
            theirs = await rows.ticket(other)
            await rows.photo(theirs, other)
            reader = _reader_cls()(mcp)
            assert await reader.count(ticket_id=str(theirs), acting_buyer_id=buyer) == 0
    finally:
        await mcp.dispose()


async def test_unknown_ticket_id_is_zero() -> None:
    mcp = mcp_app_engine()
    try:
        reader = _reader_cls()(mcp)
        assert await reader.count(ticket_id=str(uuid.uuid4()), acting_buyer_id="B-10421") == 0
    finally:
        await mcp.dispose()


@pytest.mark.parametrize(
    "ticket_id",
    [
        "not-a-uuid",
        "",
        "HL-#100231",
        "1'; DROP TABLE app.tickets; --",
        "' OR '1'='1",
        "00000000-0000-0000-0000-00000000000g",
        "\x00",
    ],
)
async def test_a_malformed_ticket_id_is_zero_and_nothing_is_damaged(ticket_id: str) -> None:
    mcp = mcp_app_engine()
    try:
        reader = _reader_cls()(mcp)
        assert await reader.count(ticket_id=ticket_id, acting_buyer_id="B-10421") == 0
        async with mcp.connect() as c:  # the view (and its engine) still work afterwards
            assert (
                await c.execute(text("SELECT count(*) FROM app.ticket_photo_evidence"))
            ).scalar_one() >= 0
    finally:
        await mcp.dispose()


async def test_a_sql_injection_in_the_buyer_id_is_data() -> None:
    buyer = f"B-ev-{uniq()}"
    mcp = mcp_app_engine()
    try:
        async with committed_rows() as rows:
            ticket = await rows.ticket(buyer)
            await rows.photo(ticket, buyer)
            reader = _reader_cls()(mcp)
            for evil in ("x' OR '1'='1", f"{buyer}' OR 'a'='a", "%", f"{buyer}%"):
                assert await reader.count(ticket_id=str(ticket), acting_buyer_id=evil) == 0
    finally:
        await mcp.dispose()


async def test_an_engine_pointing_at_a_closed_port_gives_zero_and_one_log_line() -> None:
    dead = create_engine("postgresql+asyncpg://mcp_app:hunter2@127.0.0.1:1/harborline")
    try:
        reader = _reader_cls()(dead)
        with capture_logs() as logs:
            got = await reader.count(ticket_id=str(uuid.uuid4()), acting_buyer_id="B-10421")
    finally:
        await dead.dispose()
    assert got == 0
    assert len(logs) == 1, logs  # one line, not one per retry
    assert "hunter2" not in repr(logs) and "postgresql+asyncpg://" not in repr(logs)


async def test_a_broken_engine_gives_zero_and_logs_the_error_class() -> None:
    class Boom:
        def connect(self) -> Any:
            raise RuntimeError("pool exhausted")

        def begin(self) -> Any:
            raise RuntimeError("pool exhausted")

    with capture_logs() as logs:
        got = await _reader_cls()(Boom()).count(ticket_id=str(uuid.uuid4()), acting_buyer_id="B-1")
    assert got == 0
    assert len(logs) == 1, logs
    assert "RuntimeError" in repr(logs[0])


async def _never_raises(ticket_id: str, buyer: str) -> int:
    mcp = mcp_app_engine()
    try:
        got: int = await _reader_cls()(mcp).count(ticket_id=ticket_id, acting_buyer_id=buyer)
        return got
    finally:
        await mcp.dispose()


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(ticket_id=st.text(max_size=60), buyer=st.text(max_size=60))
def test_never_raises_and_returns_a_non_negative_int(ticket_id: str, buyer: str) -> None:
    got = asyncio.run(_never_raises(ticket_id, buyer))
    assert isinstance(got, int) and not isinstance(got, bool) and got >= 0


@settings(max_examples=20, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(ticket_id=st.uuids().map(str), buyer=st.text(max_size=40))
def test_an_unknown_uuid_is_always_zero(ticket_id: str, buyer: str) -> None:
    assert asyncio.run(_never_raises(ticket_id, buyer)) == 0
