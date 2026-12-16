"""features/01_intake.feature, webhook part (M3.1).

Bound here: "New email creates a ticket", "Webhook with invalid signature is rejected",
"Duplicate Message-ID is ignored idempotently", "Replies are threaded onto the existing ticket"
(both example rows).

Bound in M3.2 (normalizer, attachments, auto-mail guard): "Automatic emails never get a reply",
"Attachments are stored and extracted within limits", "Disallowed or oversized attachments are
quarantined", "Quoted history is stripped for classification but kept for the case file",
"Non-English email keeps original and English working text".

Deferred as a whole to M6 (changelog v1.1.5; tracked in test_feature_collection.py):
"Reply rate limit protects against mail loops".

The scenarios drive the real FastAPI app in-process with the `intake` fixture (tests/fakes/
intake_env.py): in-memory object store, recording enqueuer, fixed clock, dev Postgres inside one
outer transaction that is rolled back at teardown. The Background steps only remember the
values; nothing in M3.1 reads the ERP or verifies a sender (that is identify_sender, M3.3).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from pytest_bdd import given, parsers, scenario, then, when

from fakes.eml import header, load_eml
from fakes.intake_env import STORE_BUCKET, IntakeEnv, raw_mime_key_for, sha256_hex

FEATURE = "01_intake.feature"
TICKET_REF = re.compile(r"^HL-#(\d+)$")


@scenario(FEATURE, "New email creates a ticket")
def test_new_email_creates_a_ticket() -> None: ...


@scenario(FEATURE, "Webhook with invalid signature is rejected")
def test_invalid_signature_is_rejected() -> None: ...


@scenario(FEATURE, "Duplicate Message-ID is ignored idempotently")
def test_duplicate_message_id_is_ignored() -> None: ...


@scenario(FEATURE, "Replies are threaded onto the existing ticket")
def test_replies_are_threaded() -> None: ...


# --- Background ---------------------------------------------------------------------------
@given(
    parsers.parse(
        'the ERP is seeded with buyer "{company}" (buyer_id "{buyer}", currency "{currency}")'
    )
)
def _erp_seeded(ctx: dict[str, Any], company: str, buyer: str, currency: str) -> None:
    ctx.update(company=company, buyer=buyer, currency=currency)


@given(parsers.parse('buyer "{buyer}" has a verified contact "{email}"'))
def _verified_contact(ctx: dict[str, Any], buyer: str, email: str) -> None:
    assert buyer == ctx["buyer"]
    ctx["contact"] = email


@given("the email webhook secret is configured")
def _secret_configured(intake: IntakeEnv) -> None:
    assert len(intake.secret.encode()) >= 32


# --- helpers ------------------------------------------------------------------------------
def _deliver(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], raw: bytes, **kw: Any
) -> None:
    """Snapshot the counts, then POST; the response and the counts before stay in `ctx`."""
    ctx["raw"] = raw
    ctx["tickets_before"] = run(intake.count_tickets())
    ctx["messages_before"] = run(intake.count_messages())
    ctx["events_before"] = run(intake.count_events())
    ctx["response"] = run(intake.deliver(raw, **kw))


def _ticket_no(ref: str) -> int:
    m = TICKET_REF.match(ref)
    assert m, ref
    return int(m.group(1))


# --- Given ------------------------------------------------------------------------------
@given(
    parsers.parse(
        'ticket "{ref}" exists with an outbound message whose Message-ID is "{message_id}"'
    )
)
def _ticket_with_outbound(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], ref: str, message_id: str
) -> None:
    ticket = run(intake.add_ticket(ticket_no=_ticket_no(ref)))
    run(intake.add_outbound(ticket, message_id))
    assert ticket.ref == ref
    ctx["ticket"] = ticket


@given(parsers.parse('fixture "{name}" has already been ingested'))
def _already_ingested(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], name: str
) -> None:
    _deliver(intake, run, ctx, load_eml(name))
    first = ctx["response"]
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "accepted"
    ctx["first"] = first.json()


# --- When -------------------------------------------------------------------------------
@when(parsers.parse('a signed webhook delivers ".eml" fixture "{name}" from "{sender}"'))
def _signed_webhook(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], name: str, sender: str
) -> None:
    raw = load_eml(name)
    assert sender in (header(raw, "From") or "")
    _deliver(intake, run, ctx, raw)


@when(parsers.parse('a webhook with an invalid signature delivers "{name}"'))
def _unsigned_webhook(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], name: str
) -> None:
    # correct scheme and timestamp, signed with another secret
    _deliver(intake, run, ctx, load_eml(name), secret="not-the-configured-webhook-secret-0000")


@when("the same webhook is delivered again")
def _same_webhook_again(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    ctx["tickets_before"] = run(intake.count_tickets())
    ctx["messages_before"] = run(intake.count_messages())
    ctx["events_before"] = run(intake.count_events())
    ctx["response"] = run(intake.redeliver_last())


@when(parsers.parse('an email arrives with In-Reply-To "{message_id}"'))
def _email_with_in_reply_to(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], message_id: str
) -> None:
    raw = load_eml("reply_in_reply_to.eml")
    assert header(raw, "In-Reply-To") == message_id
    ctx["expected_threaded_by"] = "in_reply_to"
    _deliver(intake, run, ctx, raw)


@when(parsers.parse('an email arrives with subject "{subject}"'))
def _email_with_subject(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], subject: str
) -> None:
    raw = load_eml("reply_subject_token.eml")
    assert header(raw, "Subject") == subject
    assert header(raw, "In-Reply-To") is None
    ctx["expected_threaded_by"] = "subject_token"
    _deliver(intake, run, ctx, raw)


# --- Then -------------------------------------------------------------------------------
@then(parsers.parse("the API responds {status:d}"))
def _api_responds(ctx: dict[str, Any], status: int) -> None:
    response = ctx["response"]
    assert response.status_code == status, response.text


@then(
    parsers.re(
        r'a ticket with status "(?P<status>[a-z_]+)" exists with (?P<n>\d+) inbound messages?$'
    )
)
def _ticket_with_status(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], status: str, n: str
) -> None:
    body = ctx["response"].json()
    ticket = run(intake.ticket(body["ticket_id"]))
    assert ticket.status == status
    assert ticket.ref == f"HL-#{body['ticket_no']}"
    assert len(run(intake.messages_of(ticket.id, "inbound"))) == int(n)
    ctx["ticket_id"] = body["ticket_id"]
    ctx["message_row_id"] = body["message_id"]


@then("the raw MIME is stored in object storage with its sha256")
def _raw_mime_stored(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    raw: bytes = ctx["raw"]
    digest = sha256_hex(raw)
    key = raw_mime_key_for(digest)
    assert intake.store.objects[key] == raw
    message = run(intake.message(ctx["message_row_id"]))
    assert message.raw_sha256 == digest
    assert message.raw_uri == f"s3://{STORE_BUCKET}/{key}"


@then(parsers.parse('a "{event_type}" event is appended to ticket_events'))
def _event_appended(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], event_type: str
) -> None:
    events = run(intake.events_of(ctx["ticket_id"]))
    matching = [e for e in events if e.type == event_type]
    assert len(matching) == 1, [e.type for e in events]
    assert matching[0].actor == "system"


@then("no ticket is created")
def _no_ticket_created(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    response = ctx["response"]
    if response.status_code == 401:
        assert response.json() == {"error": "invalid_signature"}
    assert run(intake.count_tickets()) == ctx["tickets_before"]
    assert run(intake.count_messages()) == ctx["messages_before"]
    assert run(intake.count_events()) == ctx["events_before"]
    assert intake.store.objects == {}  # nothing stored for a request that failed verification
    assert intake.enqueuer.attempts == []


@then(parsers.re(r"the ticket still has exactly (?P<n>\d+) inbound messages?$"))
def _still_exactly(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], n: str
) -> None:
    body = ctx["response"].json()
    assert body["status"] == "duplicate"
    assert body["ticket_id"] == ctx["first"]["ticket_id"]
    assert body["message_id"] == ctx["first"]["message_id"]
    assert len(run(intake.messages_of(body["ticket_id"], "inbound"))) == int(n)
    assert run(intake.count_messages()) == ctx["messages_before"]
    assert run(intake.count_tickets()) == ctx["tickets_before"]
    assert run(intake.count_events()) == ctx["events_before"]  # no extra events either


@then(parsers.parse('the message is appended to ticket "{ref}"'))
def _appended_to(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], ref: str
) -> None:
    body = ctx["response"].json()
    assert body["status"] == "accepted"
    assert body["ticket_no"] == _ticket_no(ref)
    assert body["ticket_id"] == str(ctx["ticket"].id)
    message = run(intake.message(body["message_id"]))
    assert message.ticket_id == ctx["ticket"].id
    assert message.direction == "inbound"
    received = [e for e in run(intake.events_of(ctx["ticket"].id)) if e.type == "message.received"]
    assert [e.payload["threaded_by"] for e in received] == [ctx["expected_threaded_by"]]
    assert len(run(intake.messages_of(ctx["ticket"].id))) == 2  # outbound + the new inbound


@then("no new ticket is created")
def _no_new_ticket(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    assert run(intake.count_tickets()) == ctx["tickets_before"]
    assert run(intake.count_messages()) == ctx["messages_before"] + 1
