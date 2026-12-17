# ruff: noqa: PT018
"""features/01_intake.feature, webhook part (M3.1).

Bound here: "New email creates a ticket", "Webhook with invalid signature is rejected",
"Duplicate Message-ID is ignored idempotently", "Replies are threaded onto the existing ticket"
(both example rows).

Bound in M3.2 (normalizer, attachments, auto-mail guard): "Automatic emails never get a reply"
(three example rows; nothing sent through the single outbound-mail port, node `close_silently`),
"Attachments are stored and extracted within limits", "Disallowed or oversized attachments are
quarantined", "Quoted history is stripped for classification but kept for the case file",
"Non-English email keeps original and English working text". These run the real pipeline
(`agent.pipeline.build_pipeline`) through the worker job on FakeChatModel fixtures; no real model.

Deferred as a whole to M6 (changelog v1.1.5; tracked in test_feature_collection.py):
"Reply rate limit protects against mail loops".

The scenarios drive the real FastAPI app in-process with the `intake` fixture (tests/fakes/
intake_env.py): in-memory object store, recording enqueuer, fixed clock, dev Postgres inside one
outer transaction that is rolled back at teardown. The Background steps only remember the
values; nothing in M3.1 reads the ERP or verifies a sender (that is identify_sender, M3.3).
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import Any

from pytest_bdd import given, parsers, scenario, then, when

from fakes.classify_env import (
    classification_calls,
    enrichment_calls,
    inside_block,
    other_text,
    outside_block,
)
from fakes.eml import build_eml, build_eml_with_attachments, header, load_eml, parse_eml
from fakes.fake_chat_model import FakeChatModel
from fakes.intake_env import STORE_BUCKET, IntakeEnv, raw_mime_key_for, sha256_hex

FEATURE = "01_intake.feature"
TICKET_REF = re.compile(r"^HL-#(\d+)$")
ATTACHMENTS_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "attachments"
MB = 1024 * 1024
MIME_BY_SUFFIX = {
    ".jpg": "image/jpeg",
    ".pdf": "application/pdf",
    ".exe": "application/x-msdownload",
    ".mov": "video/quicktime",
}
PDF_PHRASE = "12 cartons of oak shelving"
DAMAGE_DESCRIPTION = "Two cartons on a pallet with crushed corners and torn packaging."
BODY_MARKER = "Pallet 3 arrived crushed"  # in the attachment emails' body, never sent to a model
AUTO_MAIL_BODY = "I am out of the office until January 4th and will answer after my return.\n"


@scenario(FEATURE, "New email creates a ticket")
def test_new_email_creates_a_ticket() -> None: ...


@scenario(FEATURE, "Webhook with invalid signature is rejected")
def test_invalid_signature_is_rejected() -> None: ...


@scenario(FEATURE, "Duplicate Message-ID is ignored idempotently")
def test_duplicate_message_id_is_ignored() -> None: ...


@scenario(FEATURE, "Replies are threaded onto the existing ticket")
def test_replies_are_threaded() -> None: ...


@scenario(FEATURE, "Automatic emails never get a reply")
def test_automatic_emails_get_no_reply() -> None: ...


@scenario(FEATURE, "Attachments are stored and extracted within limits")
def test_attachments_are_stored_and_extracted() -> None: ...


@scenario(FEATURE, "Disallowed or oversized attachments are quarantined")
def test_disallowed_attachments_are_quarantined() -> None: ...


@scenario(FEATURE, "Quoted history is stripped for classification but kept for the case file")
def test_quoted_history_is_stripped() -> None: ...


@scenario(FEATURE, "Non-English email keeps original and English working text")
def test_non_english_email_keeps_both_texts() -> None: ...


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


# =============================================================================================
# M3.2: normalizer, attachments, auto-mail guard. Flow: signed webhook -> worker job with the
# real pipeline (FakeChatModel as the "fast" model, RecordingOutboundMail as the outbound port).
# =============================================================================================
def _arrive(
    intake: IntakeEnv,
    run: Callable[[Any], Any],
    ctx: dict[str, Any],
    raw: bytes,
    *,
    fast: FakeChatModel | None = None,
) -> None:
    """POST `raw` through the webhook, then run the pipeline on the stored message."""
    _deliver(intake, run, ctx, raw)
    assert ctx["response"].status_code == 200, ctx["response"].text
    body = ctx["response"].json()
    ctx["ticket_id"] = body["ticket_id"]
    ctx["message_row_id"] = body["message_id"]
    ctx["result"] = run(intake.process(body["message_id"], fast=fast))
    ctx["fast"] = intake.fast_model
    ctx["outbound"] = intake.outbound


@cache
def _quarantine_eml() -> bytes:
    """invoice.exe (2 MB) + video.mov (40 MB); built once, the bytes are not committed."""
    return build_eml_with_attachments(
        message_id="<quarantine-1@nordhavn.example>",
        subject="Invoice and video",
        body="Hello,\n\nPlease find the invoice and a video of the delivery attached.\n",
        attachments=[
            ("invoice.exe", MIME_BY_SUFFIX[".exe"], b"MZ" + bytes(2 * MB - 2)),
            ("video.mov", MIME_BY_SUFFIX[".mov"], bytes(40 * MB)),
        ],
    )


def _file_bytes(name: str) -> bytes:
    return (ATTACHMENTS_DIR / name).read_bytes()


def _run_pending_email(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    """Deliver and process the email the When steps described (once)."""
    if "result" in ctx:
        return
    kind = ctx["pending"]
    if kind == "files":
        names: list[str] = ctx["pending_names"]
        raw = build_eml_with_attachments(
            message_id="<attachments-1@nordhavn.example>",
            attachments=[(n, MIME_BY_SUFFIX[Path(n).suffix], _file_bytes(n)) for n in names],
            body=f"Hello,\n\n{BODY_MARKER}, see the attached photo and the packing list.\n",
        )
        fast = FakeChatModel.from_fixture("vision_damage")
    else:
        raw = _quarantine_eml()
        intake.allow_large_bodies(80 * MB)
        fast = FakeChatModel(responses=[])
    _arrive(intake, run, ctx, raw, fast=fast)


def _ticket_row(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> Any:
    return run(intake.ticket(ctx["ticket_id"]))


def _message_row(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> Any:
    return run(intake.message(ctx["message_row_id"]))


def _attachment_rows(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]
) -> dict[str, Any]:
    return {a.filename: a for a in run(intake.attachments_of(ctx["message_row_id"]))}


def _all_message_text(calls: list[Any]) -> str:
    return " ".join(str(m.content) for call in calls for m in call)


# --- When -------------------------------------------------------------------------------------
@when(parsers.parse('an email arrives with header "{name}" value "{value}"'))
def _email_with_auto_header(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], name: str, value: str
) -> None:
    raw = build_eml(
        message_id="<auto-1@nordhavn.example>",
        subject="Automatic reply: Where is PO NH-4471?",
        body=AUTO_MAIL_BODY,
        extra_headers={name: value},
    )
    assert header(raw, name) == value
    _arrive(intake, run, ctx, raw)


@when(parsers.re(r'an email arrives with attachments "(?P<names>[^"]+)"$'))
def _email_with_attachments(ctx: dict[str, Any], names: str) -> None:
    ctx["pending"] = "files"
    ctx["pending_names"] = [n.strip() for n in names.split(",")]


@when(parsers.parse('an email arrives with attachment "{name}" of {size:d} MB'))
def _email_with_one_big_attachment(ctx: dict[str, Any], name: str, size: int) -> None:
    assert (name, size) == ("invoice.exe", 2)  # the fixture builder carries the sizes
    ctx["pending"] = "quarantine"


@when(parsers.parse('an attachment "{name}" of {size:d} MB'))
def _and_an_attachment(ctx: dict[str, Any], name: str, size: int) -> None:
    assert (name, size) == ("video.mov", 40)
    assert ctx["pending"] == "quarantine"


@when(parsers.parse("an email arrives whose body contains {levels:d} levels of quoted replies"))
def _email_with_quoted_levels(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], levels: int
) -> None:
    raw = load_eml("quoted_six_levels.eml")
    body = parse_eml(raw).get_payload()
    assert isinstance(body, str)
    assert all(f"QUOTED-LEVEL-{n}" in body for n in range(1, levels + 1))
    assert f"QUOTED-LEVEL-{levels + 1}" not in body
    ctx["levels"] = levels
    _arrive(intake, run, ctx, raw)


@when(parsers.parse('an email in German arrives from "{sender}"'))
def _german_email(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], sender: str
) -> None:
    raw = load_eml("german_order_question.eml")
    assert sender in (header(raw, "From") or "")
    payload = parse_eml(raw).get_payload(decode=True)
    assert isinstance(payload, bytes)
    ctx["german_original"] = payload.decode("utf-8")
    _arrive(intake, run, ctx, raw, fast=FakeChatModel.from_fixture("translation_de_en"))


# --- Then: automatic mail ----------------------------------------------------------------------
@then(parsers.parse('the ticket is closed with reason "{reason}"'))
def _ticket_closed_with_reason(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], reason: str
) -> None:
    ticket = _ticket_row(intake, run, ctx)
    assert (ticket.status, ticket.status_reason) == ("closed", reason)
    result = ctx["result"]
    assert "close_silently" in result.path
    assert result.path.index("guard_input") < result.path.index("close_silently")
    assert result.path[-1] == "update_ticket"
    changes = [
        e for e in run(intake.events_of(ctx["ticket_id"])) if e.type == "ticket.status_changed"
    ]
    assert [(e.payload["from"], e.payload["to"], e.payload["reason"]) for e in changes] == [
        ("new", "closed", reason)
    ]


@then("no outbound email is sent")
def _no_outbound_email(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    assert ctx["outbound"].sent == []  # the single outbound-mail port
    assert run(intake.messages_of(ctx["ticket_id"], "outbound")) == []
    assert ctx["fast"].calls == []  # nothing was translated or described either


# --- Then: attachments -------------------------------------------------------------------------
@then("both attachments are stored with MIME type and sha256")
def _both_stored(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    _run_pending_email(intake, run, ctx)
    rows = _attachment_rows(intake, run, ctx)
    assert sorted(rows) == ["damage_photo_1.jpg", "packing_list.pdf"]
    for name, mime in (
        ("damage_photo_1.jpg", "image/jpeg"),
        ("packing_list.pdf", "application/pdf"),
    ):
        data = _file_bytes(name)
        digest = hashlib.sha256(data).hexdigest()
        row = rows[name]
        key = f"attachments/{ctx['ticket_id']}/{digest}"
        assert (row.mime, row.sha256, row.size) == (mime, digest, len(data))
        assert row.quarantined is False and row.quarantine_reason is None
        assert intake.store.objects[key] == data
        assert row.uri == f"s3://{STORE_BUCKET}/{key}"


@then(parsers.parse('"{name}" has extracted text'))
def _has_extracted_text(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], name: str
) -> None:
    _run_pending_email(intake, run, ctx)
    row = _attachment_rows(intake, run, ctx)[name]
    assert row.extracted_text is not None
    assert PDF_PHRASE in row.extracted_text


@then(parsers.parse('"{name}" has a vision summary'))
def _has_vision_summary(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], name: str
) -> None:
    _run_pending_email(intake, run, ctx)
    row = _attachment_rows(intake, run, ctx)[name]
    assert row.vision_summary == {"category": "damage", "description": DAMAGE_DESCRIPTION}
    assert row.extracted_text is None
    calls = enrichment_calls(ctx["fast"])  # M3.4: classify is a model call of its own
    assert len(calls) == 1  # the PDF never reaches a model, only the image does
    blocks = [
        b
        for m in calls[0]
        if isinstance(m.content, list)
        for b in m.content
        if isinstance(b, dict) and b.get("type") in {"image", "image_url"}
    ]
    assert len(blocks) == 1  # the image travels as a content block
    sent = _all_message_text([[m] for m in calls[0] if m.type != "human"])
    human_text = " ".join(
        str(b.get("text", ""))
        for m in calls[0]
        if m.type == "human" and isinstance(m.content, list)
        for b in m.content
        if isinstance(b, dict) and b.get("type") == "text"
    )
    assert BODY_MARKER not in sent + human_text
    assert "oak shelving" not in sent + human_text  # nor the PDF text


# --- Then: quarantine --------------------------------------------------------------------------
@then("neither attachment is processed by any model")
def _no_model_for_quarantined(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]
) -> None:
    _run_pending_email(intake, run, ctx)
    rows = _attachment_rows(intake, run, ctx)
    assert sorted(rows) == ["invoice.exe", "video.mov"]
    expected = {"invoice.exe": ("mime_not_allowed", 2 * MB), "video.mov": ("too_large", 40 * MB)}
    for name, (reason, size) in expected.items():
        row = rows[name]
        assert row.quarantined is True
        assert row.quarantine_reason == reason
        assert row.size == size
        assert len(row.sha256) == 64
        assert row.uri is None
        assert row.extracted_text is None and row.vision_summary is None
        assert not [k for k in intake.store.objects if row.sha256 in k]  # nothing stored
    assert enrichment_calls(ctx["fast"]) == []  # no description or translation call
    # No model call of the run (the classifier's included) carries either file: name, bytes as
    # base64, or extracted text. The classifier call itself is allowed (it reads the body).
    blob = json.dumps([[str(m.content) for m in call] for call in ctx["fast"].calls], default=str)
    for name in ("invoice.exe", "video.mov"):
        assert name not in blob
    for data in (b"MZ" + bytes(46), bytes(48)):  # the first bytes of each file
        assert base64.b64encode(data).decode("ascii") not in blob
    assert len(classification_calls(ctx["fast"])) <= 1
    events = [
        e for e in run(intake.events_of(ctx["ticket_id"])) if e.type == "attachment.quarantined"
    ]
    assert sorted((e.payload["filename"], e.payload["reason"]) for e in events) == [
        ("invoice.exe", "mime_not_allowed"),
        ("video.mov", "too_large"),
    ]


@then(parsers.parse('the ticket carries flag "{flag}"'))
def _ticket_has_flag(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], flag: str
) -> None:
    _run_pending_email(intake, run, ctx)
    ticket = _ticket_row(intake, run, ctx)
    assert ticket.flags.count(flag) == 1  # once, although two files were quarantined


# --- Then: quoted history ----------------------------------------------------------------------
NEWEST_TEXT = (
    "Thanks for your quick answer. Please ship the order on Monday as we agreed on the phone, "
    "and send the tracking number to our warehouse team."
)


@then("the classification input contains only the newest message text")
def _only_newest_text(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    message = _message_row(intake, run, ctx)
    assert message.language == "en"
    assert message.body_en == NEWEST_TEXT
    assert not any(line.startswith(">") for line in message.body_en.split("\n"))
    assert "QUOTED-LEVEL" not in message.body_en
    assert enrichment_calls(ctx["fast"]) == []  # English: no translation call
    # the classifier gets exactly that text, in its one delimited block (M3.4)
    (call,) = classification_calls(ctx["fast"])
    text = other_text(call)
    assert NEWEST_TEXT in inside_block(text)
    assert "QUOTED-LEVEL" not in text
    assert NEWEST_TEXT not in outside_block(text)


@then("the case file shows the full original body")
def _full_original_body(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    message = _message_row(intake, run, ctx)
    assert NEWEST_TEXT in message.body_text
    for level in range(1, ctx["levels"] + 1):
        assert f"QUOTED-LEVEL-{level}" in message.body_text
    assert ">>>>>> QUOTED-LEVEL-6" in message.body_text  # quote markers are kept as received


# --- Then: German ------------------------------------------------------------------------------
@then(parsers.parse('the message language is "{language}"'))
def _message_language(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], language: str
) -> None:
    assert _message_row(intake, run, ctx).language == language


@then("the message has both the original body and an English working translation")
def _both_texts(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    message = _message_row(intake, run, ctx)
    original: str = ctx["german_original"].strip()
    assert original in message.body_text  # the German original is kept
    translation = FakeChatModel.from_fixture("translation_de_en").responses[0].structured
    assert translation is not None
    assert message.body_en == translation["text_en"]
    assert message.body_en != message.body_text
    (call,) = enrichment_calls(ctx["fast"])
    system, human = call[0], call[-1]
    assert (system.type, human.type) == ("system", "human")
    human_text = human.content if isinstance(human.content, str) else str(human.content)
    assert human_text.count("<untrusted_email>") == 1
    assert human_text.count("</untrusted_email>") == 1
    inside = human_text.split("<untrusted_email>", 1)[1].split("</untrusted_email>", 1)[0]
    assert original in inside  # the newest text, in the block
    assert "NH-4471" not in str(system.content)  # no email text in the system message
    assert "Bestellung" not in str(system.content)
