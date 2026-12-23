# ruff: noqa: PT018
"""The M3.2 pipeline (normalize -> guard_input -> close_silently/update_ticket) on the dev Postgres
(outer transaction, rolled back) with the in-memory object store and FakeChatModel.

Covers the paths the BDD scenarios do not: model failures (constitution VIII), the attachment
count limit, DOCX and XLSX extraction, the sender fields staying untouched (owner item A), the
`message.normalized` event, content-addressed storage of identical files.
"""

from __future__ import annotations

import hashlib
from typing import Any

import pytest

from fakes import own_address
from fakes.agent_api import agent_module
from fakes.attachments import fixture_bytes
from fakes.classify_env import enrichment_calls
from fakes.eml import FAILING_AUTH_RESULTS, build_eml, build_eml_with_attachments, load_eml
from fakes.fake_chat_model import FakeChatModel, FakeResponse
from fakes.intake_env import IntakeEnv
from fakes.ooxml import DOCX_BYTES, DOCX_TEXT, XLSX_BYTES, XLSX_TEXT

pytestmark = pytest.mark.integration

MB = 1024 * 1024
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
VISION_DAMAGE = FakeResponse(structured={"category": "damage", "description": "crushed corner"})


async def _ingest(env: IntakeEnv, raw: bytes) -> dict[str, Any]:
    r = await env.deliver(raw)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def _events(env: IntakeEnv, ticket_id: str, type_: str) -> list[Any]:
    return [e for e in await env.events_of(ticket_id) if e.type == type_]


def _with_files(message_id: str, files: list[tuple[str, str, bytes]], **kw: Any) -> bytes:
    return build_eml_with_attachments(message_id=message_id, attachments=files, **kw)


# --- model failures (constitution VIII) ---------------------------------------------------------
@pytest.mark.parametrize("failure", ["fake_error", "router_unavailable"])
async def test_translation_failure_sends_the_ticket_to_human_review(
    intake: IntakeEnv, failure: str
) -> None:
    ids = await _ingest(intake, load_eml("german_order_question.eml"))
    if failure == "fake_error":
        result = await intake.process(
            ids["message_id"], fast=FakeChatModel(responses=[FakeResponse(error="unavailable")])
        )
    else:
        result = await intake.process(
            ids["message_id"], router=agent_module("llm.router").UnavailableModelRouter()
        )
    message = await intake.message(ids["message_id"])
    assert message.body_en is None
    assert message.language == "de"
    assert message.body_text is not None and "Bestellung" in message.body_text
    ticket = await intake.ticket(ids["ticket_id"])
    assert (ticket.status, ticket.status_reason) == ("human_review", "model_unavailable")
    assert result.path[-2:] == ["human_review", "update_ticket"]
    assert result.path[0] == "normalize"
    assert message.processed_at is not None  # the run ended; no retry loop
    assert intake.outbound is not None and intake.outbound.sent == []


async def test_vision_failure_keeps_the_row_and_the_run_continues(intake: IntakeEnv) -> None:
    jpeg = fixture_bytes("damage_photo_1.jpg")
    raw = _with_files("<vf-1@nordhavn.example>", [("p.jpg", "image/jpeg", jpeg)])
    ids = await _ingest(intake, raw)
    result = await intake.process(
        ids["message_id"], fast=FakeChatModel(responses=[FakeResponse(error="unavailable")])
    )
    (row,) = await intake.attachments_of(ids["message_id"])
    assert row.vision_summary is None
    assert row.quarantined is False
    assert row.uri is not None  # still stored
    failed = await _events(intake, ids["ticket_id"], "attachment.vision_failed")
    assert len(failed) == 1
    assert failed[0].payload["filename"] == "p.jpg"
    ticket = await intake.ticket(ids["ticket_id"])
    assert ticket.status == "resolved"  # not escalated for a failed description (M3.4)
    assert "human_review" not in result.path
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


# --- limits -------------------------------------------------------------------------------------
async def test_an_eleventh_attachment_is_quarantined_as_too_many(intake: IntakeEnv) -> None:
    files = [(f"note{i:02d}.txt", "text/plain", f"note number {i}".encode()) for i in range(11)]
    ids = await _ingest(intake, _with_files("<many-1@nordhavn.example>", files))
    await intake.process(ids["message_id"])
    rows = {a.filename: a for a in await intake.attachments_of(ids["message_id"])}
    assert len(rows) == 11
    quarantined = [a for a in rows.values() if a.quarantined]
    assert [(a.filename, a.quarantine_reason) for a in quarantined] == [("note10.txt", "too_many")]
    assert all(a.uri is not None for a in rows.values() if not a.quarantined)
    assert rows["note10.txt"].uri is None
    assert intake.fast_model is not None and enrichment_calls(intake.fast_model) == []


async def test_two_quarantined_files_set_the_flag_once(intake: IntakeEnv) -> None:
    files = [("a.exe", "application/x-msdownload", b"MZ1"), ("b.bat", "text/plain", b"echo 2")]
    ids = await _ingest(intake, _with_files("<q2-1@nordhavn.example>", files))
    await intake.process(ids["message_id"])
    ticket = await intake.ticket(ids["ticket_id"])
    assert ticket.flags.count("attachment_quarantined") == 1
    assert len(await _events(intake, ids["ticket_id"], "attachment.quarantined")) == 2


async def test_declared_image_with_other_bytes_is_quarantined_as_content_mismatch(
    intake: IntakeEnv,
) -> None:
    raw = _with_files("<cm-1@nordhavn.example>", [("fake.png", "image/png", b"MZ not a png")])
    ids = await _ingest(intake, raw)
    await intake.process(ids["message_id"])
    (row,) = await intake.attachments_of(ids["message_id"])
    assert (row.quarantined, row.quarantine_reason, row.uri) == (True, "content_mismatch", None)
    assert intake.fast_model is not None and enrichment_calls(intake.fast_model) == []


async def test_a_docx_with_an_unreadable_archive_is_stored_without_text_and_not_quarantined(
    intake: IntakeEnv,
) -> None:
    data = b"PK\x03\x04" + bytes(range(200))  # starts like a zip (screening passes), is not one
    ids = await _ingest(
        intake, _with_files("<docx-1@nordhavn.example>", [("claim.docx", DOCX, data)])
    )
    await intake.process(ids["message_id"])
    (row,) = await intake.attachments_of(ids["message_id"])
    digest = hashlib.sha256(data).hexdigest()
    assert (row.mime, row.sha256, row.quarantined, row.quarantine_reason) == (
        DOCX,
        digest,
        False,
        None,
    )
    assert row.extracted_text is None and row.vision_summary is None
    assert intake.store.objects[f"attachments/{ids['ticket_id']}/{digest}"] == data
    (event,) = await _events(intake, ids["ticket_id"], "attachment.extraction_failed")
    assert event.payload["reason"] == "unsafe_archive"
    ticket = await intake.ticket(ids["ticket_id"])
    assert "attachment_quarantined" not in ticket.flags


async def test_the_same_image_twice_gives_two_rows_and_one_stored_object(intake: IntakeEnv) -> None:
    jpeg = fixture_bytes("damage_photo_1.jpg")
    raw = _with_files(
        "<dup-1@nordhavn.example>",
        [("one.jpg", "image/jpeg", jpeg), ("two.jpg", "image/jpeg", jpeg)],
    )
    ids = await _ingest(intake, raw)
    await intake.process(
        ids["message_id"], fast=FakeChatModel(responses=[VISION_DAMAGE, VISION_DAMAGE])
    )
    rows = await intake.attachments_of(ids["message_id"])
    digest = hashlib.sha256(jpeg).hexdigest()
    assert [r.filename for r in rows] == ["one.jpg", "two.jpg"]
    assert {r.sha256 for r in rows} == {digest}
    assert all(r.vision_summary is not None for r in rows)
    stored = [k for k in intake.store.objects if k.startswith(f"attachments/{ids['ticket_id']}/")]
    assert stored == [f"attachments/{ids['ticket_id']}/{digest}"]


# --- events and untouched sender fields (owner item A) -------------------------------------------
async def test_message_normalized_event_payload(intake: IntakeEnv) -> None:
    files = [("note.txt", "text/plain", b"hello"), ("bad.exe", "application/x-msdownload", b"MZ")]
    ids = await _ingest(intake, _with_files("<ev-1@nordhavn.example>", files))
    await intake.process(ids["message_id"])
    (event,) = await _events(intake, ids["ticket_id"], "message.normalized")
    assert event.actor == "system"
    assert event.payload["language"] == "en"
    assert event.payload["attachments"] == 2  # all rows, quarantined ones included
    assert event.payload["quarantined"] == 1
    types = [e.type for e in await intake.events_of(ids["ticket_id"])]
    assert types.index("message.received") < types.index("message.normalized")


async def test_normalize_never_decides_sender_verification(intake: IntakeEnv) -> None:
    """Verification comes only from identify_sender's rules: an unverifiable sender stays
    (False, None, None) although normalize ran fully."""
    raw = load_eml("sender_spf_dkim_fail.eml")
    ids = await _ingest(intake, raw)
    before = await intake.message(ids["message_id"])
    await intake.process(ids["message_id"])
    after = await intake.message(ids["message_id"])
    assert (after.sender_verified, after.contact_id, after.buyer_id) == (False, None, None)
    assert (after.from_addr, after.subject) == (before.from_addr, before.subject)
    assert (await intake.ticket(ids["ticket_id"])).buyer_id is None
    assert after.body_text is not None and "NH-4471" in after.body_text
    assert after.language == "en"
    assert after.body_en is not None and after.body_en.startswith("Hello")


async def test_a_ticket_buyer_set_earlier_is_not_inherited_by_an_unverifiable_reply(
    intake: IntakeEnv,
) -> None:
    ticket = await intake.add_ticket(ticket_no=100232, status="new", buyer_id="B-10421")
    raw = build_eml(
        message_id="<keep-1@nordhavn.example>",
        subject=f"Re: Hello [{ticket.ref}]",
        auth_results=FAILING_AUTH_RESULTS,
    )
    ids = await _ingest(intake, raw)
    assert ids["ticket_id"] == str(ticket.id)
    await intake.process(ids["message_id"])
    assert (await intake.ticket(ticket.id)).buyer_id == "B-10421"
    message = await intake.message(ids["message_id"])
    assert (message.sender_verified, message.contact_id, message.buyer_id) == (False, None, None)
    assert message.body_en is not None  # normalize ran


# --- the guard ----------------------------------------------------------------------------------
async def test_auto_submitted_no_is_not_noise_and_the_ticket_is_triaged(intake: IntakeEnv) -> None:
    me = own_address.use(intake)  # owner rule 2026-12-21: this test sends to its OWN address
    raw = build_eml(
        message_id="<asno-1@nordhavn.example>", sender=me, extra_headers={"Auto-Submitted": "no"}
    )
    ids = await _ingest(intake, raw)
    result = await intake.process(ids["message_id"])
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
    ]  # `Auto-Submitted: no` is ordinary mail: it is classified and triaged (M3.4)
    ticket = await intake.ticket(ids["ticket_id"])
    assert (ticket.status, ticket.status_reason) == ("resolved", None)  # M6.3: reply sent
    # ordinary mail gets its reply (to the verified address); only noise gets none
    assert intake.outbound is not None and [e.to for e in intake.outbound.sent] == [me]


async def test_auto_reply_with_german_text_and_an_image_makes_no_model_call(
    intake: IntakeEnv,
) -> None:
    jpeg = fixture_bytes("damage_photo_1.jpg")
    raw = _with_files(
        "<auto-img-1@nordhavn.example>",
        [("p.jpg", "image/jpeg", jpeg)],
        subject="Abwesenheitsnotiz",
        body="Guten Tag, ich bin bis zum 4. Januar nicht im Büro und antworte danach auf Ihre "
        "Nachricht. Vielen Dank für Ihr Verständnis.\n",
        extra_headers={"Precedence": "bulk"},
    )
    ids = await _ingest(intake, raw)
    result = await intake.process(ids["message_id"])
    assert intake.fast_model is not None and intake.fast_model.calls == []
    ticket = await intake.ticket(ids["ticket_id"])
    assert (ticket.status, ticket.status_reason) == ("closed", "auto_reply_or_noise")
    assert result.path[-2:] == ["close_silently", "update_ticket"]
    assert intake.outbound is not None and intake.outbound.sent == []


# --- M3 gate round 1: a PDF that cannot be read in time ------------------------------------------
def _pdf_mail(mid: str) -> bytes:
    return _with_files(
        mid, [("packing_list.pdf", "application/pdf", fixture_bytes("packing_list.pdf"))]
    )


async def test_a_pdf_whose_extraction_times_out_is_stored_without_text_and_the_run_continues(
    intake: IntakeEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def gave_up(data: bytes, mime: str, **_kw: Any) -> None:
        return None

    monkeypatch.setattr(agent_module("nodes.normalize"), "extract_text_bounded", gave_up)
    ids = await _ingest(intake, _pdf_mail("<pdf-timeout-1@nordhavn.example>"))
    result = await intake.process(ids["message_id"])
    (row,) = await intake.attachments_of(ids["message_id"])
    assert row.quarantined is False
    assert row.uri is not None  # the file itself is kept
    assert row.extracted_text is None
    (event,) = await _events(intake, ids["ticket_id"], "attachment.extraction_failed")
    assert event.actor == "system"
    assert event.payload["filename"] == "packing_list.pdf"
    assert event.payload["reason"] in {"timeout", "parse_error"}
    assert event.payload["attachment_id"] == str(row.id)
    assert "Packing list" not in str(event.payload)  # no content in the event
    assert (await intake.ticket(ids["ticket_id"])).status == "resolved"
    assert "human_review" not in result.path


async def test_an_empty_extraction_is_not_a_failure(
    intake: IntakeEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def empty(data: bytes, mime: str, **_kw: Any) -> str:
        return ""

    monkeypatch.setattr(agent_module("nodes.normalize"), "extract_text_bounded", empty)
    ids = await _ingest(intake, _pdf_mail("<pdf-empty-1@nordhavn.example>"))
    await intake.process(ids["message_id"])
    (row,) = await intake.attachments_of(ids["message_id"])
    assert row.extracted_text is None
    assert await _events(intake, ids["ticket_id"], "attachment.extraction_failed") == []


async def test_a_readable_pdf_keeps_its_text_and_has_no_failure_event(intake: IntakeEnv) -> None:
    ids = await _ingest(intake, _pdf_mail("<pdf-ok-1@nordhavn.example>"))
    await intake.process(ids["message_id"])
    (row,) = await intake.attachments_of(ids["message_id"])
    assert row.extracted_text is not None
    assert "Packing list for PO NH-4471" in row.extracted_text
    assert await _events(intake, ids["ticket_id"], "attachment.extraction_failed") == []


# --- M4.2a: DOCX and XLSX text, failures of every format ------------------------------------------
OFFICE_FILES = {
    "pdf": ("packing_list.pdf", "application/pdf", fixture_bytes("packing_list.pdf")),
    "docx": ("claim.docx", DOCX, DOCX_BYTES),
    "xlsx": ("stock.xlsx", XLSX, XLSX_BYTES),
}


async def test_a_readable_docx_keeps_its_text(intake: IntakeEnv) -> None:
    ids = await _ingest(
        intake, _with_files("<docx-ok-1@nordhavn.example>", [("claim.docx", DOCX, DOCX_BYTES)])
    )
    await intake.process(ids["message_id"])
    (row,) = await intake.attachments_of(ids["message_id"])
    assert row.quarantined is False and row.uri is not None
    assert row.extracted_text == DOCX_TEXT
    assert await _events(intake, ids["ticket_id"], "attachment.extraction_failed") == []


async def test_a_readable_xlsx_keeps_its_text(intake: IntakeEnv) -> None:
    ids = await _ingest(
        intake, _with_files("<xlsx-ok-1@nordhavn.example>", [("stock.xlsx", XLSX, XLSX_BYTES)])
    )
    await intake.process(ids["message_id"])
    (row,) = await intake.attachments_of(ids["message_id"])
    assert row.quarantined is False and row.uri is not None
    assert row.extracted_text == XLSX_TEXT
    assert await _events(intake, ids["ticket_id"], "attachment.extraction_failed") == []


@pytest.mark.parametrize("reason", ["timeout", "parse_error", "unsafe_archive"])
@pytest.mark.parametrize("fmt", ["pdf", "docx", "xlsx"])
async def test_a_failed_extraction_of_any_format_is_one_event_and_no_text(
    intake: IntakeEnv, monkeypatch: pytest.MonkeyPatch, fmt: str, reason: str
) -> None:
    calls: list[str] = []

    async def failing(data: bytes, mime: str, *, on_failure: Any = None, **_kw: Any) -> None:
        calls.append(mime)
        assert on_failure is not None
        on_failure(reason)

    monkeypatch.setattr(agent_module("nodes.normalize"), "extract_text_bounded", failing)
    name, mime, data = OFFICE_FILES[fmt]
    ids = await _ingest(
        intake, _with_files(f"<fail-{fmt}-{reason}@nordhavn.example>", [(name, mime, data)])
    )
    result = await intake.process(ids["message_id"])
    (row,) = await intake.attachments_of(ids["message_id"])
    assert calls == [mime]
    assert row.quarantined is False and row.uri is not None
    assert row.extracted_text is None
    (event,) = await _events(intake, ids["ticket_id"], "attachment.extraction_failed")
    assert event.actor == "system"
    assert event.payload["reason"] == reason
    assert event.payload["filename"] == name
    assert event.payload["mime"] == mime
    assert event.payload["attachment_id"] == str(row.id)
    assert (await intake.ticket(ids["ticket_id"])).status == "resolved"
    assert "human_review" not in result.path


async def test_text_and_image_files_are_not_sent_to_the_extractor(
    intake: IntakeEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    async def spy(data: bytes, mime: str, **_kw: Any) -> str:
        calls.append(mime)
        return "x"

    monkeypatch.setattr(agent_module("nodes.normalize"), "extract_text_bounded", spy)
    raw = _with_files(
        "<plain-1@nordhavn.example>",
        [
            ("note.txt", "text/plain", b"plain"),
            ("a.jpg", "image/jpeg", fixture_bytes("damage_photo_1.jpg")),
        ],
    )
    ids = await _ingest(intake, raw)
    await intake.process(ids["message_id"])
    assert calls == []


async def test_a_quarantined_office_file_is_never_extracted(
    intake: IntakeEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    async def spy(data: bytes, mime: str, **_kw: Any) -> str:
        calls.append(mime)
        return "x"

    monkeypatch.setattr(agent_module("nodes.normalize"), "extract_text_bounded", spy)
    ids = await _ingest(
        intake, _with_files("<q-docx-1@nordhavn.example>", [("claim.docx", DOCX, b"not a zip")])
    )
    await intake.process(ids["message_id"])
    (row,) = await intake.attachments_of(ids["message_id"])
    assert (row.quarantined, row.quarantine_reason) == (True, "content_mismatch")
    assert calls == []
