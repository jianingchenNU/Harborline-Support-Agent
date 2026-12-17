# ruff: noqa: PT018
"""M3.8 end to end: mails with photos through the real intake pipeline (IntakeEnv, FakeChatModel
vision answers `damage`), then the `PgPhotoEvidenceReader` as role `mcp_app` on a committed copy of
the resulting rows.

IntakeEnv's transaction is rolled back and `ticket_events` is append-only, so the rows of the
ticket (tickets, messages, attachments only, no events) are copied under new ids into the dev
database, read as `mcp_app` and removed again (fakes/evidence_pg). The seed of
`WriteEnv(second_buyer=True)` seeds the same second buyer B-20977 as the contact fake."""

from __future__ import annotations

import importlib
from typing import Any

import pytest

from fakes.attachments import fixture_bytes
from fakes.contacts import ANNA, BUYER_A, BUYER_B, OTHER_BUYER_CONTACT, FakeContactLookup
from fakes.eml import build_eml_with_attachments
from fakes.evidence_pg import CommittedRows, committed_rows, mcp_app_engine
from fakes.fake_chat_model import FakeChatModel, FakeResponse
from fakes.intake_env import IntakeEnv
from fakes.mcp_write_env import BUYER_B as SEED_BUYER_B
from fakes.mcp_write_env import WriteEnv

pytestmark = pytest.mark.integration

DAMAGE = FakeResponse(structured={"category": "damage", "description": "crushed carton"})
FIRST_ID = "<ev-e2e-1@nordhavn.example>"


def _photo(n: int) -> tuple[str, str, bytes]:
    """Photo number n: the fixture JPEG plus a distinct trailer, so each has its own sha256."""
    return (f"photo{n}.jpg", "image/jpeg", fixture_bytes("damage_photo_1.jpg") + f"-{n}".encode())


def _mail(mid: str, photo: int, **kw: Any) -> bytes:
    return build_eml_with_attachments(message_id=mid, attachments=[_photo(photo)], **kw)


def _spoofed(raw: bytes) -> bytes:
    return raw.replace(b"spf=pass", b"spf=fail").replace(b"dkim=pass", b"dkim=fail")


def _as_kystbo(raw: bytes) -> bytes:
    return raw.replace(b"nordhavn.example;", b"kystbo.example;").replace(
        b"header.d=nordhavn.example", b"header.d=kystbo.example"
    )


async def _ingest(env: IntakeEnv, raw: bytes) -> dict[str, Any]:
    r = await env.deliver(raw)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def _copy_committed(env: IntakeEnv, rows: CommittedRows, ticket_id: str) -> str:
    """Copy the ticket of IntakeEnv (still uncommitted there) to committed rows; returns its id."""
    t = await env.ticket(ticket_id)
    new_ticket = await rows.ticket(t.buyer_id)
    for message in await env.messages_of(ticket_id):
        new_message = await rows.message(
            new_ticket,
            buyer_id=message.buyer_id,
            verified=message.sender_verified,
            direction=message.direction,
        )
        for a in await env.attachments_of(message.id):
            await rows.attach(
                new_message,
                digest=a.sha256,
                mime=a.mime,
                summary=a.vision_summary,
                quarantined=a.quarantined,
            )
    return str(new_ticket)


async def test_two_verified_photos_count_and_spoofed_and_cross_buyer_photos_do_not(
    intake: IntakeEnv, tmp_path: Any
) -> None:
    assert SEED_BUYER_B == BUYER_B  # the second seeded buyer of the MCP fixture
    WriteEnv(tmp_path, second_buyer=True)  # the seed builds with the second buyer present
    lookup = FakeContactLookup()

    # 1. Anna's verified mail: two different damage photos
    raw = build_eml_with_attachments(
        message_id=FIRST_ID, attachments=[_photo(1), _photo(2)], sender=ANNA
    )
    first = await _ingest(intake, raw)
    await intake.process(
        first["message_id"], fast=FakeChatModel(responses=[DAMAGE, DAMAGE]), contacts=lookup
    )
    assert (await intake.ticket(first["ticket_id"])).buyer_id == BUYER_A
    assert (await intake.message(first["message_id"])).sender_verified is True

    # 2. a spoofed reply on the thread with a third photo
    spoof = _spoofed(
        _mail("<ev-e2e-2@nordhavn.example>", 3, extra_headers={"In-Reply-To": FIRST_ID})
    )
    second = await _ingest(intake, spoof)
    assert second["ticket_id"] == first["ticket_id"]
    await intake.process(
        second["message_id"], fast=FakeChatModel(responses=[DAMAGE]), contacts=lookup
    )
    assert (await intake.message(second["message_id"])).sender_verified is False

    # 3. a verified contact of ANOTHER buyer on the thread with a fourth photo (cross-buyer)
    cross = _as_kystbo(
        _mail(
            "<ev-e2e-3@kystbo.example>",
            4,
            sender=OTHER_BUYER_CONTACT,
            extra_headers={"In-Reply-To": FIRST_ID},
        )
    )
    third = await _ingest(intake, cross)
    assert third["ticket_id"] == first["ticket_id"]
    await intake.process(
        third["message_id"], fast=FakeChatModel(responses=[DAMAGE]), contacts=lookup
    )
    cross_message = await intake.message(third["message_id"])
    assert (cross_message.sender_verified, cross_message.buyer_id) == (True, BUYER_B)

    # every photo is stored with a damage description: the verification alone decides
    for mid in (first, second, third):
        rows_ = await intake.attachments_of(mid["message_id"])
        assert rows_ and all((a.vision_summary or {}).get("category") == "damage" for a in rows_)
    digests = {
        a.sha256
        for mid in (first, second, third)
        for a in await intake.attachments_of(mid["message_id"])
    }
    assert len(digests) == 4

    # 4. the reader, as mcp_app, on a committed copy of the ticket
    evidence = importlib.import_module("commerce_mcp.evidence")
    mcp = mcp_app_engine()
    try:
        async with committed_rows() as rows:
            ticket = await _copy_committed(intake, rows, first["ticket_id"])
            reader = evidence.PgPhotoEvidenceReader(mcp)
            assert await reader.count(ticket_id=ticket, acting_buyer_id=BUYER_A) == 2
            assert await reader.count(ticket_id=ticket, acting_buyer_id=BUYER_B) == 0
            assert await reader.count(ticket_id=ticket, acting_buyer_id="B-99999") == 0
    finally:
        await mcp.dispose()
