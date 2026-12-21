# ruff: noqa: PT018
"""Node `identify_sender` (M3.3, FR-ID-01..03, owner item A) on the dev Postgres through the whole
flow: webhook -> worker job -> pipeline. Sender verification is per message: the result is stored
on the message row; `tickets.buyer_id` is set once, by the first VERIFIED message; a threaded
message never inherits the ticket's buyer. Fake contact lookup, FakeChatModel, no network."""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from common.errors import Unavailable
from fakes import own_address
from fakes.classify_env import classification_calls, enrichment_calls
from fakes.contacts import (
    ANNA,
    ANNA_CONTACT,
    BUYER_A,
    BUYER_B,
    OTHER_BUYER_CONTACT,
    UNVERIFIED,
    FakeContactLookup,
    contacts_for,
)
from fakes.eml import FAILING_AUTH_RESULTS, build_eml, load_eml
from fakes.intake_env import IntakeEnv

pytestmark = pytest.mark.integration

FIRST_ID = "<sender-verified-1@nordhavn.example>"  # Message-ID of sender_verified.eml
KYSTBO_AUTH = (
    "mx.harborline.example; spf=pass smtp.mailfrom=kystbo.example;"
    " dkim=pass header.d=kystbo.example",
)
ELSEWHERE_AUTH = (
    "mx.harborline.example; spf=pass smtp.mailfrom=elsewhere.example;"
    " dkim=pass header.d=elsewhere.example",
)
PAYLOAD_KEYS = {
    "address",
    "verified",
    "reasons",
    "spf_aligned",
    "dkim_aligned",
    "matched_contact_id",
    "authserv_id",
}


async def _ingest(env: IntakeEnv, raw: bytes) -> dict[str, Any]:
    r = await env.deliver(raw)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def _run(
    env: IntakeEnv, raw: bytes, lookup: FakeContactLookup | None = None
) -> tuple[dict[str, Any], Any]:
    ids = await _ingest(env, raw)
    result = await env.process(ids["message_id"], contacts=lookup)
    return ids, result


async def _verified_first(env: IntakeEnv, lookup: FakeContactLookup) -> dict[str, Any]:
    ids, result = await _run(env, load_eml("sender_verified.eml"), lookup)
    assert result.sender["verified"] is True
    assert (await env.ticket(ids["ticket_id"])).buyer_id == BUYER_A
    return ids


async def _events(env: IntakeEnv, ticket_id: str, type_: str) -> list[Any]:
    return [e for e in await env.events_of(ticket_id) if e.type == type_]


async def _identified(env: IntakeEnv, ticket_id: str) -> list[Any]:
    return [e for e in await env.events_of(ticket_id) if e.type == "sender.identified"]


def _reply_in_reply_to(mid: str, **kw: Any) -> bytes:
    return build_eml(message_id=mid, in_reply_to=FIRST_ID, subject="Re: Where is PO NH-4471?", **kw)


async def _reply_with_token(env: IntakeEnv, ticket_id: str, mid: str, **kw: Any) -> bytes:
    ref = (await env.ticket(ticket_id)).ref
    return build_eml(message_id=mid, subject=f"Re: Where is PO NH-4471? [{ref}]", **kw)


# --- a verified first message ---------------------------------------------------------------
async def test_verified_first_message_sets_message_and_ticket(intake: IntakeEnv) -> None:
    lookup = FakeContactLookup()
    ids, result = await _run(intake, load_eml("sender_verified.eml"), lookup)

    message = await intake.message(ids["message_id"])
    assert message.sender_verified is True
    assert (message.contact_id, message.buyer_id) == (ANNA_CONTACT, BUYER_A)
    expected = {
        "address": ANNA,
        "verified": True,
        "reasons": [],
        "spf_aligned": True,
        "dkim_aligned": True,
        "matched_contact_id": ANNA_CONTACT,
        "authserv_id": "mx.harborline.example",
    }
    assert message.auth_results == expected

    ticket = await intake.ticket(ids["ticket_id"])
    assert (ticket.buyer_id, ticket.contact_id) == (BUYER_A, ANNA_CONTACT)
    assert ticket.flags == []

    (event,) = await _identified(intake, ids["ticket_id"])
    assert event.actor == "system"
    assert set(event.payload) >= PAYLOAD_KEYS
    assert {k: event.payload[k] for k in PAYLOAD_KEYS} == expected

    assert "identify_sender" in result.path
    assert result.path[:3] == ["normalize", "guard_input", "identify_sender"]
    assert result.path == [
        "normalize",
        "guard_input",
        "identify_sender",
        "classify",
        "plan_subtasks",
        "run_sop",
        "risk_gate",
        "draft_reply",  # M6.1 (graph 1.3)
        "guard_output",
        "send_gate",
        "send_reply",  # M6.3
        "update_ticket",
    ]
    assert "human_review" not in result.path
    assert "unverified_sender" not in result.flags
    assert result.sender["verified"] is True
    assert (result.sender["buyer_id"], result.sender["contact_id"]) == (BUYER_A, ANNA_CONTACT)


async def test_identify_sender_makes_no_model_call_and_one_lookup(intake: IntakeEnv) -> None:
    me = own_address.use(intake)  # owner rule 2026-12-21: this test sends to its OWN address
    lookup = FakeContactLookup(contacts_for(me))
    await _run(intake, own_address.load_eml("sender_verified.eml"), lookup)
    assert intake.fast_model is not None
    assert enrichment_calls(intake.fast_model) == []  # M3.4: only the classifier uses a model
    assert len(classification_calls(intake.fast_model)) == 1
    assert lookup.calls == [me]  # once, with the lower-cased address
    # M6.3: the verified sender's reply is sent, once, to the verified address only
    assert intake.outbound is not None and [e.to for e in intake.outbound.sent] == [me]


async def test_the_lookup_gets_the_lower_cased_address(intake: IntakeEnv) -> None:
    lookup = FakeContactLookup()
    raw = build_eml(
        message_id="<case-1@nordhavn.example>", sender="Anna Berg <Anna.Berg@Nordhavn.EXAMPLE>"
    )
    ids, _ = await _run(intake, raw, lookup)
    assert lookup.calls == [ANNA]
    assert (await intake.message(ids["message_id"])).sender_verified is True


# --- spoofed senders -----------------------------------------------------------------------
@pytest.mark.parametrize(
    "fixture",
    [
        "sender_spf_dkim_fail.eml",
        "sender_spoofed_foreign_authserv.eml",
        "sender_spoofed_unaligned_dkim.eml",
        "sender_forged_own_authserv_below.eml",
    ],
)
async def test_a_spoofed_sender_is_unverified_and_gets_no_buyer(
    intake: IntakeEnv, fixture: str
) -> None:
    ids, result = await _run(intake, load_eml(fixture))
    message = await intake.message(ids["message_id"])
    assert message.sender_verified is False
    assert (message.contact_id, message.buyer_id) == (None, None)
    assert message.auth_results is not None
    assert message.auth_results["verified"] is False
    assert message.auth_results["reasons"] == ["auth_not_aligned"]
    assert message.auth_results["matched_contact_id"] == ANNA_CONTACT
    ticket = await intake.ticket(ids["ticket_id"])
    assert (ticket.buyer_id, ticket.contact_id) == (None, None)
    assert "unverified_sender" in result.flags
    # M5.2 (owner ruling 2026-12-19): the creating message's SOP needs account data, so the
    # flag is also stored on the ticket, once, with its event naming the message
    assert ticket.flags == ["unverified_sender"]
    marked = [
        e for e in await intake.events_of(ids["ticket_id"]) if e.type == "ticket.unverified_sender"
    ]
    assert [e.payload for e in marked] == [{"message_id": ids["message_id"]}]
    assert result.sender["verified"] is False
    assert result.sender["buyer_id"] is None
    # the run continues: identify_sender did not send it to a human (the SOP may, later)
    assert "human_review" not in result.path[: result.path.index("classify")]
    assert "classify" in result.path and "run_sop" in result.path
    (event,) = await _identified(intake, ids["ticket_id"])
    assert event.payload["verified"] is False


async def test_no_authentication_results_at_all_is_unverified(intake: IntakeEnv) -> None:
    raw = build_eml(message_id="<no-ar-1@nordhavn.example>", auth_results=[])
    ids, result = await _run(intake, raw)
    message = await intake.message(ids["message_id"])
    assert message.sender_verified is False
    assert message.auth_results is not None
    assert message.auth_results["reasons"] == ["no_trusted_auth_results"]
    assert "unverified_sender" in result.flags


async def test_a_stranger_is_unverified_with_contact_not_found(intake: IntakeEnv) -> None:
    raw = build_eml(
        message_id="<stranger-1@evil.example>",
        sender="mallory@evil.example",
        auth_results=["mx.harborline.example; spf=pass smtp.mailfrom=evil.example"],
    )
    ids, _ = await _run(intake, raw)
    message = await intake.message(ids["message_id"])
    assert message.auth_results is not None
    assert message.auth_results["reasons"] == ["contact_not_found"]
    assert message.auth_results["matched_contact_id"] is None
    assert (await intake.ticket(ids["ticket_id"])).buyer_id is None


async def test_a_known_but_unverified_contact_is_not_verified(intake: IntakeEnv) -> None:
    raw = build_eml(
        message_id="<unv-1@elsewhere.example>", sender=UNVERIFIED, auth_results=ELSEWHERE_AUTH
    )
    ids, result = await _run(intake, raw)
    message = await intake.message(ids["message_id"])
    assert message.sender_verified is False
    assert (message.contact_id, message.buyer_id) == (None, None)
    assert message.auth_results is not None
    assert message.auth_results["reasons"] == ["contact_unverified"]
    assert message.auth_results["matched_contact_id"] == "C-10421-2"
    assert message.auth_results["spf_aligned"] is True
    assert (await intake.ticket(ids["ticket_id"])).buyer_id is None
    assert "unverified_sender" in result.flags


# --- item A: per message, never inherited from the ticket ------------------------------------
@pytest.mark.parametrize("via", ["in_reply_to", "subject_token"])
async def test_a_spoofed_reply_on_a_verified_thread_is_unverified(
    intake: IntakeEnv, via: str
) -> None:
    lookup = FakeContactLookup()
    first = await _verified_first(intake, lookup)
    mid = f"<spoof-{via}@evil.example>"
    if via == "in_reply_to":
        raw = _reply_in_reply_to(mid, auth_results=FAILING_AUTH_RESULTS)
    else:
        raw = await _reply_with_token(
            intake, first["ticket_id"], mid, auth_results=FAILING_AUTH_RESULTS
        )
    ids = await _ingest(intake, raw)
    assert ids["ticket_id"] == first["ticket_id"]  # threaded onto the same ticket
    result = await intake.process(ids["message_id"], contacts=lookup)

    message = await intake.message(ids["message_id"])
    assert message.sender_verified is False
    assert (message.contact_id, message.buyer_id) == (None, None)
    ticket = await intake.ticket(first["ticket_id"])
    assert ticket.buyer_id == BUYER_A  # unchanged
    assert result.sender["verified"] is False
    assert result.sender["buyer_id"] is None  # never the ticket's buyer
    assert "unverified_sender" in result.flags
    assert "unverified_sender" not in ticket.flags
    assert "human_review" not in result.path[: result.path.index("classify")]
    assert "classify" in result.path and "run_sop" in result.path


@pytest.mark.parametrize("via", ["in_reply_to", "subject_token"])
async def test_a_spoof_with_a_foreign_authserv_claim_on_a_verified_thread(
    intake: IntakeEnv, via: str
) -> None:
    lookup = FakeContactLookup()
    first = await _verified_first(intake, lookup)
    forged = [
        "mx.harborline.example; spf=fail smtp.mailfrom=evil.example; dkim=none",
        "mx.attacker.example; spf=pass smtp.mailfrom=nordhavn.example;"
        " dkim=pass header.d=nordhavn.example",
    ]
    mid = f"<spoof2-{via}@evil.example>"
    if via == "in_reply_to":
        raw = _reply_in_reply_to(mid, auth_results=forged)
    else:
        raw = await _reply_with_token(intake, first["ticket_id"], mid, auth_results=forged)
    ids = await _ingest(intake, raw)
    result = await intake.process(ids["message_id"], contacts=lookup)
    assert (await intake.message(ids["message_id"])).sender_verified is False
    assert result.sender["verified"] is False
    assert (await intake.ticket(first["ticket_id"])).buyer_id == BUYER_A


async def test_a_genuine_second_reply_is_verified_and_leaves_the_ticket_buyer(
    intake: IntakeEnv,
) -> None:
    lookup = FakeContactLookup()
    first = await _verified_first(intake, lookup)
    ids = await _ingest(intake, _reply_in_reply_to("<genuine-2@nordhavn.example>"))
    result = await intake.process(ids["message_id"], contacts=lookup)
    message = await intake.message(ids["message_id"])
    assert (message.sender_verified, message.buyer_id) == (True, BUYER_A)
    assert (await intake.ticket(first["ticket_id"])).buyer_id == BUYER_A
    assert result.sender["verified"] is True
    assert (await intake.ticket(first["ticket_id"])).flags == []
    assert len(await _identified(intake, first["ticket_id"])) == 2  # one per message


async def test_the_ticket_gets_its_buyer_from_the_first_verified_message(
    intake: IntakeEnv,
) -> None:
    lookup = FakeContactLookup()
    first, _ = await _run(intake, load_eml("sender_spf_dkim_fail.eml"), lookup)
    assert (await intake.ticket(first["ticket_id"])).buyer_id is None
    raw = build_eml(
        message_id="<verified-later@nordhavn.example>",
        in_reply_to="<sender-fail-1@nordhavn.example>",
    )
    ids = await _ingest(intake, raw)
    assert ids["ticket_id"] == first["ticket_id"]
    result = await intake.process(ids["message_id"], contacts=lookup)
    assert result.sender["verified"] is True
    ticket = await intake.ticket(first["ticket_id"])
    assert (ticket.buyer_id, ticket.contact_id) == (BUYER_A, ANNA_CONTACT)
    assert (await intake.message(first["message_id"])).sender_verified is False  # not rewritten


# --- item A: a verified contact of ANOTHER buyer on the thread -------------------------------
def _other_buyer_mail(ref: str, mid: str) -> bytes:
    return build_eml(
        message_id=mid,
        subject=f"Re: Where is PO NH-4471? [{ref}]",
        sender=f"Lars Holm <{OTHER_BUYER_CONTACT}>",
        auth_results=KYSTBO_AUTH,
    )


async def test_cross_buyer_message_is_appended_and_flagged_and_the_ticket_status_stays(
    intake: IntakeEnv,
) -> None:
    lookup = FakeContactLookup()
    first = await _verified_first(intake, lookup)
    ref = (await intake.ticket(first["ticket_id"])).ref
    ids = await _ingest(intake, _other_buyer_mail(ref, "<cross-1@kystbo.example>"))
    assert ids["ticket_id"] == first["ticket_id"]
    result = await intake.process(ids["message_id"], contacts=lookup)

    message = await intake.message(ids["message_id"])
    assert message.sender_verified is True
    assert (message.contact_id, message.buyer_id) == ("C-20977-1", BUYER_B)
    ticket = await intake.ticket(first["ticket_id"])
    assert ticket.buyer_id == BUYER_A  # never changed
    assert ticket.contact_id == ANNA_CONTACT
    assert ticket.flags.count("cross_account_reference") == 1
    # owner ruling 3 (2026-12-17) replaces item A's "ends in human_review": the TICKET keeps its
    # status; the run may still end at node human_review (node names are a public contract)
    assert (ticket.status, ticket.status_reason) == ("resolved", None)  # M6.3
    assert [
        e.payload for e in await _events(intake, first["ticket_id"], "ticket.status_changed")
    ] == [
        {"from": "new", "to": "triaged", "reason": None},  # the first message's, nothing else
        {"from": "triaged", "to": "in_progress", "reason": None},  # M6.3: its reply is sent
        {"from": "in_progress", "to": "resolved", "reason": None},
    ]
    (flagged,) = await _events(intake, first["ticket_id"], "ticket.cross_account_reference")
    assert flagged.actor == "system"
    assert flagged.payload == {"message_id": ids["message_id"], "reason": "cross_buyer_sender"}
    assert result.review_reason == "cross_buyer_sender"
    assert result.path[-3:] == ["identify_sender", "human_review", "update_ticket"]
    assert result.sender["buyer_id"] == BUYER_B  # its own buyer, never the ticket's
    assert result.sender["buyer_id"] != ticket.buyer_id
    assert lookup.calls[-1] == OTHER_BUYER_CONTACT  # nothing but the contact lookup was called
    assert "classify" not in result.path  # M3.4: a run sent to a human is not classified
    assert intake.fast_model is not None and intake.fast_model.calls == []
    assert intake.outbound is not None and intake.outbound.sent == []
    assert len(await intake.messages_of(first["ticket_id"], "inbound")) == 2  # appended


async def test_the_cross_account_flag_is_added_once_across_messages(intake: IntakeEnv) -> None:
    lookup = FakeContactLookup()
    first = await _verified_first(intake, lookup)
    ref = (await intake.ticket(first["ticket_id"])).ref
    for n in (1, 2):
        ids = await _ingest(intake, _other_buyer_mail(ref, f"<cross-n{n}@kystbo.example>"))
        result = await intake.process(ids["message_id"], contacts=lookup)
        assert result.review_reason == "cross_buyer_sender"
    ticket = await intake.ticket(first["ticket_id"])
    assert ticket.flags.count("cross_account_reference") == 1
    assert ticket.buyer_id == BUYER_A
    assert (ticket.status, ticket.status_reason) == ("resolved", None)  # ruling 3 (+M6.3: sent)
    assert len(await _events(intake, first["ticket_id"], "ticket.cross_account_reference")) == 2


async def test_the_database_still_refuses_to_change_the_ticket_buyer(intake: IntakeEnv) -> None:
    lookup = FakeContactLookup()
    first = await _verified_first(intake, lookup)
    ref = (await intake.ticket(first["ticket_id"])).ref
    ids = await _ingest(intake, _other_buyer_mail(ref, "<cross-db@kystbo.example>"))
    await intake.process(ids["message_id"], contacts=lookup)
    async with intake.factory() as s:
        with pytest.raises(DBAPIError):
            await s.execute(
                text("UPDATE app.tickets SET buyer_id = :b WHERE id = :i"),
                {"b": BUYER_B, "i": first["ticket_id"]},
            )
        await s.rollback()
    assert (await intake.ticket(first["ticket_id"])).buyer_id == BUYER_A


# --- ERP not reachable -----------------------------------------------------------------------
async def test_contact_lookup_unavailable_goes_to_human_review(intake: IntakeEnv) -> None:
    lookup = FakeContactLookup(error=Unavailable("commerce-mcp is down"))
    ids, result = await _run(intake, load_eml("sender_verified.eml"), lookup)
    message = await intake.message(ids["message_id"])
    assert message.sender_verified is False
    assert (message.contact_id, message.buyer_id) == (None, None)
    assert message.auth_results is not None
    assert "contact_lookup_unavailable" in message.auth_results["reasons"]
    ticket = await intake.ticket(ids["ticket_id"])
    assert (ticket.status, ticket.status_reason) == ("human_review", "erp_unavailable")
    assert ticket.buyer_id is None
    assert result.review_reason == "erp_unavailable"
    assert result.path[-3:] == ["identify_sender", "human_review", "update_ticket"]
    assert result.sender["verified"] is False


# --- automatic mail never reaches identify_sender ----------------------------------------------
async def test_an_auto_reply_is_closed_before_any_sender_lookup(intake: IntakeEnv) -> None:
    lookup = FakeContactLookup()
    raw = build_eml(
        message_id="<auto-1@nordhavn.example>",
        subject="Out of office",
        extra_headers={"Auto-Submitted": "auto-replied"},
    )
    _, result = await _run(intake, raw, lookup)
    assert lookup.calls == []
    assert "identify_sender" not in result.path
    assert "close_silently" in result.path


# --- M3 gate round 1 (BLOCKER-1): a wildcard hit on the contact lookup ------------------------
class WildcardHitLookup(FakeContactLookup):
    """Simulates the old `=ilike` bug: for any address that looks like Anna's with a wildcard
    character, the lookup answers with ANNA'S contact, carrying her STORED address."""

    async def find_by_email(self, address: str) -> Any:
        self.calls.append(address)
        info_cls: Any = importlib.import_module("guards.sender").ContactInfo
        return info_cls(contact_id=ANNA_CONTACT, buyer_id=BUYER_A, email=ANNA, verified=True)


async def test_a_wildcard_lookalike_address_is_not_verified_as_the_contact(
    intake: IntakeEnv,
) -> None:
    lookalike = "anna_berg@nordhavn.example"  # `_` matches `.` in an =ilike pattern
    raw = build_eml(message_id="<lookalike-1@nordhavn.example>", sender=lookalike)
    ids, result = await _run(intake, raw, WildcardHitLookup())
    message = await intake.message(ids["message_id"])
    assert message.sender_verified is False
    assert (message.contact_id, message.buyer_id) == (None, None)
    assert message.auth_results is not None
    assert message.auth_results["verified"] is False
    assert "contact_mismatch" in message.auth_results["reasons"]
    assert message.auth_results["spf_aligned"] is True
    assert message.auth_results["dkim_aligned"] is True
    ticket = await intake.ticket(ids["ticket_id"])
    assert (ticket.buyer_id, ticket.contact_id) == (None, None)
    assert "unverified_sender" in result.flags
    assert result.sender["buyer_id"] is None
