# ruff: noqa: PT018
"""POST /v1/inbound/email/generic against the dev Postgres (outer transaction, rolled back).

Covers the response shape, header capture, generated Message-ID, threading (order, status
rules), event order and payloads, and owner item A: the webhook never sets sender_verified,
contact_id or buyer_id (that is identify_sender, M3.3).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from fakes.eml import build_eml, load_eml
from fakes.intake_env import (
    FIXED_NOW,
    STORE_BUCKET,
    IntakeEnv,
    raw_mime_key_for,
    sha256_hex,
)

pytestmark = pytest.mark.integration

OUT1 = "<out-1@harborline.example>"
OUT2 = "<out-2@harborline.example>"


async def _deliver_ok(env: IntakeEnv, raw: bytes) -> dict[str, Any]:
    r = await env.deliver(raw)
    assert r.status_code == 200, r.text
    return r.json()


async def _event_types(env: IntakeEnv, ticket_id: str) -> list[str]:
    return [e.type for e in await env.events_of(ticket_id)]


# --- response, row, events --------------------------------------------------------------
async def test_response_shape_and_stored_row(intake_api: IntakeEnv) -> None:
    raw = load_eml("order_status_new.eml")
    r = await intake_api.deliver(raw)
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"status", "ticket_id", "ticket_no", "message_id"}
    assert body["status"] == "accepted"
    assert isinstance(body["ticket_no"], int) and body["ticket_no"] >= 100001
    UUID(body["ticket_id"])
    UUID(body["message_id"])

    m = await intake_api.message(body["message_id"])
    assert str(m.ticket_id) == body["ticket_id"]
    assert (m.direction, m.channel) == ("inbound", "email")
    assert m.message_id == "<order-status-1@nordhavn.example>"
    assert m.in_reply_to is None
    assert m.references == []
    assert m.from_addr == "anna.berg@nordhavn.example"
    assert m.to_addrs == ["support@harborline.example"]
    assert m.subject == "Where is PO NH-4471?"
    assert m.received_at == FIXED_NOW
    assert m.body_text is None  # the normalizer is M3.2
    assert m.raw_sha256 == sha256_hex(raw)
    assert m.raw_uri == f"s3://{STORE_BUCKET}/{raw_mime_key_for(sha256_hex(raw))}"
    assert intake_api.store.objects == {raw_mime_key_for(sha256_hex(raw)): raw}
    assert m.processed_at is None  # the worker sets it
    ticket = await intake_api.ticket(body["ticket_id"])
    assert ticket.status == "new"
    assert intake_api.enqueuer.enqueued == [m.id]


async def test_from_address_is_lower_cased_and_stripped_of_the_display_name(
    intake_api: IntakeEnv,
) -> None:
    raw = build_eml(
        message_id="<case-1@nordhavn.example>", sender='"Anna B" <Anna.Berg@Nordhavn.EXAMPLE>'
    )
    body = await _deliver_ok(intake_api, raw)
    assert (await intake_api.message(body["message_id"])).from_addr == "anna.berg@nordhavn.example"


async def test_all_headers_are_kept_as_lists_with_original_case(intake_api: IntakeEnv) -> None:
    body = await _deliver_ok(intake_api, load_eml("order_status_new.eml"))
    headers = (await intake_api.message(body["message_id"])).headers
    assert headers["Authentication-Results"][0].startswith("mx.harborline.example;")
    assert "dkim=pass" in headers["Authentication-Results"][0]
    received = headers["Received"]
    assert len(received) == 2 and received[0].startswith("from mail.nordhavn.example")
    assert headers["Message-ID"] == ["<order-status-1@nordhavn.example>"]
    assert headers["Subject"] == ["Where is PO NH-4471?"]


async def test_header_names_keep_their_original_case(intake_api: IntakeEnv) -> None:
    raw = build_eml(message_id="<case-2@nordhavn.example>", extra_headers={"X-Mixed-CASE": "1"})
    body = await _deliver_ok(intake_api, raw)
    headers = (await intake_api.message(body["message_id"])).headers
    assert headers["X-Mixed-CASE"] == ["1"]


async def test_message_without_message_id_gets_a_generated_one(intake_api: IntakeEnv) -> None:
    raw = build_eml(message_id=None, subject="No id")
    body = await _deliver_ok(intake_api, raw)
    m = await intake_api.message(body["message_id"])
    assert m.message_id == f"<{sha256_hex(raw)}@generated.harborline.example>"
    again = await intake_api.deliver(raw)  # the same bytes are the same message
    assert again.status_code == 200 and again.json()["status"] == "duplicate"
    assert again.json()["message_id"] == body["message_id"]


async def test_new_ticket_events_order_and_payloads(intake_api: IntakeEnv) -> None:
    raw = load_eml("order_status_new.eml")
    body = await _deliver_ok(intake_api, raw)
    events = await intake_api.events_of(body["ticket_id"])
    assert [e.type for e in events] == ["ticket.created", "message.received"]
    assert {e.actor for e in events} == {"system"}
    assert events[0].payload["ticket_no"] == body["ticket_no"]
    assert events[1].payload == {
        "message_id": body["message_id"],
        "rfc_message_id": "<order-status-1@nordhavn.example>",
        "raw_sha256": sha256_hex(raw),
        "threaded_by": "none",
    }


async def test_a_fresh_message_is_never_verified_and_has_no_buyer(intake_api: IntakeEnv) -> None:
    body = await _deliver_ok(intake_api, load_eml("order_status_new.eml"))
    m = await intake_api.message(body["message_id"])
    assert m.sender_verified is False
    assert (m.contact_id, m.buyer_id) == (None, None)
    t = await intake_api.ticket(body["ticket_id"])
    assert (t.buyer_id, t.contact_id) == (None, None)


# --- duplicates ------------------------------------------------------------------------
async def test_duplicate_returns_the_existing_ids_and_changes_nothing(
    intake_api: IntakeEnv,
) -> None:
    raw = load_eml("order_status_new.eml")
    first = await _deliver_ok(intake_api, raw)
    before = (
        await intake_api.count_tickets(),
        await intake_api.count_messages(),
        await intake_api.count_events(),
    )
    second = await _deliver_ok(intake_api, raw)
    assert second == {**first, "status": "duplicate"}
    after = (
        await intake_api.count_tickets(),
        await intake_api.count_messages(),
        await intake_api.count_events(),
    )
    assert after == before


async def test_duplicate_is_decided_by_message_id_not_by_the_bytes(intake_api: IntakeEnv) -> None:
    first = await _deliver_ok(
        intake_api, build_eml(message_id="<dup-1@nordhavn.example>", body="first copy\n")
    )
    other_bytes = build_eml(message_id="<dup-1@nordhavn.example>", body="second copy\n")
    second = await _deliver_ok(intake_api, other_bytes)
    assert second["status"] == "duplicate"
    assert second["message_id"] == first["message_id"]
    assert len(await intake_api.messages_of(first["ticket_id"], "inbound")) == 1


# --- threading --------------------------------------------------------------------------
async def _ticket_with_outbound(
    intake_api: IntakeEnv, ticket_no: int, message_id: str, **kw: Any
) -> Any:
    ticket = await intake_api.add_ticket(ticket_no=ticket_no, **kw)
    await intake_api.add_outbound(ticket, message_id)
    return ticket


async def test_in_reply_to_threads(intake_api: IntakeEnv) -> None:
    t = await _ticket_with_outbound(intake_api, 100231, OUT1)
    body = await _deliver_ok(intake_api, load_eml("reply_in_reply_to.eml"))
    assert body["status"] == "accepted" and body["ticket_id"] == str(t.id)
    assert body["ticket_no"] == 100231
    received = [e for e in await intake_api.events_of(t.id) if e.type == "message.received"]
    assert received[0].payload["threaded_by"] == "in_reply_to"
    assert "ticket.created" not in await _event_types(intake_api, str(t.id))


async def test_in_reply_to_matches_an_earlier_inbound_message_too(intake_api: IntakeEnv) -> None:
    first = await _deliver_ok(intake_api, build_eml(message_id="<first@nordhavn.example>"))
    reply = build_eml(
        message_id="<second@nordhavn.example>", in_reply_to="<first@nordhavn.example>"
    )
    second = await _deliver_ok(intake_api, reply)
    assert second["ticket_id"] == first["ticket_id"]


async def test_references_thread_when_in_reply_to_is_unknown(intake_api: IntakeEnv) -> None:
    t = await _ticket_with_outbound(intake_api, 100231, OUT1)
    raw = build_eml(
        message_id="<refs-1@nordhavn.example>",
        in_reply_to="<unknown@nowhere.example>",
        references=f"<root@nordhavn.example> {OUT1} <unknown2@nowhere.example>",
    )
    body = await _deliver_ok(intake_api, raw)
    assert body["ticket_id"] == str(t.id)
    received = [e for e in await intake_api.events_of(t.id) if e.type == "message.received"]
    assert received[0].payload["threaded_by"] == "references"


async def test_references_are_searched_from_last_to_first(intake_api: IntakeEnv) -> None:
    a = await _ticket_with_outbound(intake_api, 100231, OUT1)
    b = await _ticket_with_outbound(intake_api, 100232, OUT2)
    raw = build_eml(message_id="<refs-2@nordhavn.example>", references=f"{OUT1} {OUT2}")
    body = await _deliver_ok(intake_api, raw)
    assert body["ticket_id"] == str(b.id) != str(a.id)


async def test_subject_token_threads_when_headers_do_not(intake_api: IntakeEnv) -> None:
    t = await _ticket_with_outbound(intake_api, 100231, OUT1)
    body = await _deliver_ok(intake_api, load_eml("reply_subject_token.eml"))
    assert body["ticket_id"] == str(t.id)
    received = [e for e in await intake_api.events_of(t.id) if e.type == "message.received"]
    assert received[0].payload["threaded_by"] == "subject_token"


async def test_in_reply_to_wins_over_a_subject_token_for_another_ticket(
    intake_api: IntakeEnv,
) -> None:
    a = await _ticket_with_outbound(intake_api, 100231, OUT1)
    b = await intake_api.add_ticket(ticket_no=100232)
    raw = build_eml(
        message_id="<prec-1@nordhavn.example>",
        in_reply_to=OUT1,
        subject=f"Re: something [{b.ref}]",
    )
    body = await _deliver_ok(intake_api, raw)
    assert body["ticket_id"] == str(a.id)


async def test_references_win_over_a_subject_token_for_another_ticket(
    intake_api: IntakeEnv,
) -> None:
    a = await _ticket_with_outbound(intake_api, 100231, OUT1)
    b = await intake_api.add_ticket(ticket_no=100232)
    raw = build_eml(
        message_id="<prec-2@nordhavn.example>", references=OUT1, subject=f"Re: x [{b.ref}]"
    )
    assert (await _deliver_ok(intake_api, raw))["ticket_id"] == str(a.id)


async def test_unknown_subject_token_creates_a_new_ticket(intake_api: IntakeEnv) -> None:
    before = await intake_api.count_tickets()
    raw = build_eml(message_id="<tok-1@nordhavn.example>", subject="Re: x [HL-#999999999]")
    body = await _deliver_ok(intake_api, raw)
    assert await intake_api.count_tickets() == before + 1
    assert body["ticket_no"] != 999999999


# --- status rules -----------------------------------------------------------------------
async def _reply_to(intake_api: IntakeEnv, ticket: Any, mid: str) -> dict[str, Any]:
    return await _deliver_ok(intake_api, build_eml(message_id=mid, in_reply_to=OUT1))


async def test_reply_to_a_closed_ticket_opens_a_new_linked_ticket(intake_api: IntakeEnv) -> None:
    old = await _ticket_with_outbound(intake_api, 100231, OUT1, status="closed")
    before = await intake_api.count_tickets()
    body = await _reply_to(intake_api, old, "<closed-1@nordhavn.example>")
    assert await intake_api.count_tickets() == before + 1
    assert body["ticket_id"] != str(old.id)
    new = await intake_api.ticket(body["ticket_id"])
    assert new.status == "new"
    types = await _event_types(intake_api, body["ticket_id"])
    assert types[0] == "ticket.created"
    assert "message.received" in types
    (linked,) = [
        e for e in await intake_api.events_of(body["ticket_id"]) if e.type == "ticket.linked"
    ]
    assert linked.actor == "system"
    assert linked.payload == {
        "previous_ticket_id": str(old.id),
        "previous_ticket_no": 100231,
    }
    # the closed ticket is untouched: no new message, still closed
    assert (await intake_api.ticket(old.id)).status == "closed"
    assert len(await intake_api.messages_of(old.id, "inbound")) == 0


async def test_reply_to_a_recently_resolved_ticket_is_appended_and_the_worker_reopens_it(
    intake: IntakeEnv,
) -> None:
    """Owner ruling 2 (2026-12-17): the webhook only appends; whether the ticket reopens depends
    on who sent the message, which only the worker (identify_sender) knows."""
    t = await _ticket_with_outbound(intake, 100231, OUT1)
    await intake.age_ticket(t, days=3, status="resolved")
    body = await _reply_to(intake, t, "<reopen-1@nordhavn.example>")
    assert body["ticket_id"] == str(t.id)
    assert (await intake.ticket(t.id)).status == "resolved"  # still, at the webhook
    assert [e for e in await intake.events_of(t.id) if e.type == "ticket.status_changed"] == []
    assert len(await intake.messages_of(t.id, "inbound")) == 1

    await intake.process(body["message_id"])  # Anna: a verified contact
    changed = [e for e in await intake.events_of(t.id) if e.type == "ticket.status_changed"]
    assert changed[0].actor == "system"
    assert (changed[0].payload["from"], changed[0].payload["to"]) == ("resolved", "reopened")
    # M6.3: the worker's reply to the reopened ticket is sent and resolves it again, so the
    # reopening is read from the status events, not from the status after the run
    moves = [
        (e.payload["from"], e.payload["to"])
        for e in await intake.events_of(t.id)
        if e.type == "ticket.status_changed"
    ]
    assert moves[:2] == [("resolved", "reopened"), ("reopened", "triaged")]


async def test_exactly_14_days_after_resolution_still_reopens(intake: IntakeEnv) -> None:
    t = await _ticket_with_outbound(intake, 100231, OUT1)
    await intake.age_ticket(t, days=14, status="resolved")
    body = await _reply_to(intake, t, "<reopen-2@nordhavn.example>")
    assert body["ticket_id"] == str(t.id)
    assert (await intake.ticket(t.id)).status == "resolved"
    await intake.process(body["message_id"])
    # M6.3: the worker's reply to the reopened ticket is sent and resolves it again, so the
    # reopening is read from the status events, not from the status after the run
    moves = [
        (e.payload["from"], e.payload["to"])
        for e in await intake.events_of(t.id)
        if e.type == "ticket.status_changed"
    ]
    assert moves[:2] == [("resolved", "reopened"), ("reopened", "triaged")]


async def test_reply_to_a_ticket_resolved_over_14_days_ago_opens_a_new_linked_ticket(
    intake_api: IntakeEnv,
) -> None:
    t = await _ticket_with_outbound(intake_api, 100231, OUT1)
    await intake_api.age_ticket(t, days=14 + 1 / 1440, status="resolved")  # 14 days and 1 minute
    body = await _reply_to(intake_api, t, "<old-1@nordhavn.example>")
    assert body["ticket_id"] != str(t.id)
    assert (await intake_api.ticket(t.id)).status == "resolved"
    linked = [e for e in await intake_api.events_of(body["ticket_id"]) if e.type == "ticket.linked"]
    assert [e.payload["previous_ticket_no"] for e in linked] == [100231]


@pytest.mark.parametrize(
    "status",
    [
        "new",
        "triaged",
        "in_progress",
        "awaiting_approval",
        "awaiting_customer",
        "escalated",
        "human_review",
        "reopened",
    ],
)
async def test_reply_to_an_open_ticket_is_appended_and_the_status_stays(
    intake_api: IntakeEnv, status: str
) -> None:
    t = await _ticket_with_outbound(intake_api, 100231, OUT1, status=status)
    body = await _reply_to(intake_api, t, f"<open-{status}@nordhavn.example>")
    assert body["ticket_id"] == str(t.id)
    assert (await intake_api.ticket(t.id)).status == status
    assert "ticket.status_changed" not in await _event_types(intake_api, str(t.id))


# --- owner item A: the webhook never decides who the sender is --------------------------
@pytest.mark.parametrize("via", ["in_reply_to", "subject_token"])
async def test_threaded_reply_never_inherits_the_ticket_buyer(
    intake_api: IntakeEnv, via: str
) -> None:
    t = await _ticket_with_outbound(intake_api, 100231, OUT1, buyer_id="B-10421")
    if via == "in_reply_to":
        raw = load_eml("reply_in_reply_to.eml")
    else:
        raw = load_eml("reply_subject_token.eml")
    body = await _deliver_ok(intake_api, raw)
    assert body["ticket_id"] == str(t.id)
    m = await intake_api.message(body["message_id"])
    assert m.sender_verified is False
    assert m.buyer_id is None
    assert m.contact_id is None
    assert (await intake_api.ticket(t.id)).buyer_id == "B-10421"  # set once by a verified message


async def test_a_message_from_a_stranger_threaded_onto_a_buyer_ticket_is_unverified(
    intake_api: IntakeEnv,
) -> None:
    t = await _ticket_with_outbound(intake_api, 100231, OUT1, buyer_id="B-10421")
    raw = build_eml(
        message_id="<spoof-1@evil.example>",
        sender="mallory@evil.example",
        subject=f"Re: Your shipment [{t.ref}]",
    )
    body = await _deliver_ok(intake_api, raw)
    m = await intake_api.message(body["message_id"])
    assert (m.sender_verified, m.buyer_id, m.contact_id) == (False, None, None)
    assert m.from_addr == "mallory@evil.example"
    assert (await intake_api.ticket(t.id)).buyer_id == "B-10421"


# --- M3.3: an automatic message never changes a ticket's status (FR-INT-04) --------------
AUTO_HEADERS: dict[str, dict[str, str]] = {
    "auto_submitted": {"Auto-Submitted": "auto-replied"},
    "precedence_bulk": {"Precedence": "bulk"},
    "x_autoreply": {"X-Autoreply": "yes"},
}


@pytest.mark.parametrize("kind", sorted(AUTO_HEADERS))
async def test_an_auto_reply_is_appended_to_a_resolved_ticket_without_reopening_it(
    intake_api: IntakeEnv, kind: str
) -> None:
    t = await _ticket_with_outbound(intake_api, 100231, OUT1)
    await intake_api.age_ticket(t, days=1, status="resolved")
    events_before = len(await intake_api.events_of(t.id))
    raw = build_eml(
        message_id=f"<auto-{kind}@nordhavn.example>",
        in_reply_to=OUT1,
        subject="Out of office",
        extra_headers=AUTO_HEADERS[kind],
    )
    body = await _deliver_ok(intake_api, raw)
    assert body["ticket_id"] == str(t.id)
    assert len(await intake_api.messages_of(t.id, "inbound")) == 1
    assert (await intake_api.ticket(t.id)).status == "resolved"
    types = await _event_types(intake_api, str(t.id))
    assert "ticket.status_changed" not in types
    assert "message.received" in types
    assert len(await intake_api.events_of(t.id)) == events_before + 1  # only message.received


async def test_an_auto_reply_with_the_subject_token_does_not_reopen_either(
    intake_api: IntakeEnv,
) -> None:
    t = await _ticket_with_outbound(intake_api, 100231, OUT1)
    await intake_api.age_ticket(t, days=1, status="resolved")
    raw = build_eml(
        message_id="<auto-token-1@nordhavn.example>",
        subject=f"Automatic reply: Your shipment [{t.ref}]",
        extra_headers={"Auto-Submitted": "auto-generated"},
    )
    body = await _deliver_ok(intake_api, raw)
    assert body["ticket_id"] == str(t.id)
    assert (await intake_api.ticket(t.id)).status == "resolved"


async def test_an_auto_reply_to_a_closed_ticket_still_opens_a_new_linked_ticket(
    intake_api: IntakeEnv,
) -> None:
    old = await _ticket_with_outbound(intake_api, 100231, OUT1, status="closed")
    raw = build_eml(
        message_id="<auto-closed-1@nordhavn.example>",
        in_reply_to=OUT1,
        extra_headers={"Auto-Submitted": "auto-replied"},
    )
    body = await _deliver_ok(intake_api, raw)
    assert body["ticket_id"] != str(old.id)
    assert (await intake_api.ticket(old.id)).status == "closed"
    linked = [e for e in await intake_api.events_of(body["ticket_id"]) if e.type == "ticket.linked"]
    assert len(linked) == 1


async def test_auto_submitted_no_is_a_normal_message_and_reopens(intake: IntakeEnv) -> None:
    t = await _ticket_with_outbound(intake, 100231, OUT1)
    await intake.age_ticket(t, days=1, status="resolved")
    raw = build_eml(
        message_id="<auto-no-1@nordhavn.example>",
        in_reply_to=OUT1,
        extra_headers={"Auto-Submitted": "no"},
    )
    body = await _deliver_ok(intake, raw)
    assert (await intake.ticket(t.id)).status == "resolved"
    await intake.process(body["message_id"])
    # M6.3: the worker's reply to the reopened ticket is sent and resolves it again, so the
    # reopening is read from the status events, not from the status after the run
    moves = [
        (e.payload["from"], e.payload["to"])
        for e in await intake.events_of(t.id)
        if e.type == "ticket.status_changed"
    ]
    assert moves[:2] == [("resolved", "reopened"), ("reopened", "triaged")]
