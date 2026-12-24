# ruff: noqa: PT018, F811, F401, E501
"""M6.2b change F: the output guards on an approver's edited reply text at the decision API.

Owner ruling (change F, verbatim): "Approver-edited reply text: the code checks block (422 with
the findings; nothing stored as approved); the Haiku check on a human's text is advisory (stored
and shown, not blocking); the decision event records that the text was edited and by whom."
Change C: "The Haiku guard can only hold a reply."  For a human's text it cannot even hold: it is
advisory.

Interface (`fakes/m62b_env.py`): `create_app(..., reply_guard=...)`; the guard is awaited as
`await reply_guard(body_text, ticket_id=..., message_id=...) -> list[{check, detail}]` only after
the code checks passed; its findings are stored on the new `approved` draft version with source
"guard" and returned in the approval detail `draft_reply.findings`; an error is one advisory
finding `guard_unavailable`. The code checks of M6.1 (amount, blank) gain: `unauthorized_discount`
(a percentage), `internal_data`, `other_party_pii` (another party's email, phone, IBAN or address;
the ticket's sender and Harborline are not other parties).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest

from fakes.m54b_env import Env, Req, SigningKeys, eur
from fakes.m54b_fixtures import signing_keys
from fakes.number_evidence_builders import stamped

pytestmark = pytest.mark.integration


def run_evidence() -> dict[str, Any]:
    """The snapshot of these drafts: the run proposed EUR 1,150.00, no approver amount (S3)."""
    from fakes.number_evidence_builders import evidence, goods, money

    return evidence(facts=[*(money(m) for m in (115000,)), goods(2)]).to_json()


CLEAN = "Hello Anna, we issue a credit note of EUR 1,150.00 for the damaged goods. Kind regards"
ADVISORY = {"check": "unsupported_claim", "detail": "no source says the credit arrives today"}


class RecordingReplyGuard:
    """The advisory Haiku check of a human's text, as the decision API calls it."""

    def __init__(
        self, findings: list[dict[str, str]] | None = None, error: Exception | None = None
    ) -> None:
        self.findings = list(findings or [])
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def __call__(
        self, body_text: str, *, ticket_id: uuid.UUID, message_id: uuid.UUID, facts: Any
    ) -> list[dict[str, str]]:
        self.calls.append({"text": body_text, "ticket_id": ticket_id, "message_id": message_id})
        if self.error is not None:
            raise self.error
        return list(self.findings)


async def open_env(keys: SigningKeys, guard: RecordingReplyGuard) -> Env:
    return Env(keys, reply_guard=guard)


@pytest.fixture
async def guard() -> RecordingReplyGuard:
    return RecordingReplyGuard()


@pytest.fixture
async def genv(signing_keys: SigningKeys, guard: RecordingReplyGuard) -> AsyncIterator[Env]:
    e = await open_env(signing_keys, guard)
    try:
        yield e
    finally:
        await e.close()


async def add_draft(env: Env, req: Req, *, version: int = 1, body: str = "Dear buyer, ...") -> None:
    from sqlalchemy import text

    async with env.owner.begin() as c:
        await c.execute(
            text(
                "INSERT INTO app.reply_drafts (id, ticket_id, message_id, version, kind, language,"
                " subject, body_text, paragraphs, citations, commitments, status, author,"
                " evidence_snapshot)"
                " VALUES (gen_random_uuid(), :t, :m, :v, 'reply', 'en', '[HL-#1] Re: x', :b,"
                " CAST(:p AS jsonb), '[]'::jsonb, '[]'::jsonb, 'ready', 'agent',"
                " CAST(:snap AS jsonb))"
            ),
            {
                "t": req.ticket_id,
                "m": req.message_id,
                "v": version,
                "b": body,
                "p": json.dumps([{"subtask": "damage_claim", "text": body, "citations": []}]),
                "snap": json.dumps(stamped(run_evidence(), req.message_id)),
            },
        )


async def drafts(env: Env, req: Req) -> list[dict[str, Any]]:
    from sqlalchemy import text

    async with env.owner.connect() as c:
        rows = (
            (
                await c.execute(
                    text("SELECT * FROM app.reply_drafts WHERE message_id = :m ORDER BY version"),
                    {"m": req.message_id},
                )
            )
            .mappings()
            .all()
        )
    return [dict(r) for r in rows]


def stored_findings(draft: dict[str, Any]) -> list[dict[str, Any]]:
    value = draft["findings"]
    return json.loads(value) if isinstance(value, str) else list(value)


async def untouched(env: Env, req: Req) -> None:
    row = await env.row(req.id)
    assert (row["status"], row["revision"]) == ("awaiting_approval", 1)
    assert await env.decisions(req.id) == []
    assert [(d["version"], d["status"]) for d in await drafts(env, req)] == [
        (1, "ready")
    ]  # nothing stored as approved


# --- the code checks block, whatever the Haiku check would say --------------------------------------------------
@pytest.mark.parametrize(
    ("text", "check"),
    [
        (
            "We issue a credit note of EUR 1,150.00 and give you 10% off your next order.",
            "unauthorized_discount",
        ),
        (
            "We issue a credit note of EUR 1,150.00. Our cost price and margin are low.",
            "internal_data",
        ),
        (
            "We issue a credit note of EUR 1,150.00. Ask lars.holm@kystbo.example.",
            "other_party_pii",
        ),
        (
            "We issue a credit note of EUR 1,150.00. Pay to DE89 3704 0044 0532 0130 00.",
            "other_party_pii",
        ),
        ("We issue a credit note of EUR 1,150.00. Call +45 31 12 34 56.", "other_party_pii"),
    ],
)
async def test_a_code_finding_is_a_422_with_findings_and_nothing_is_stored_as_approved(
    genv: Env, guard: RecordingReplyGuard, text: str, check: str
) -> None:
    sam = await genv.user(["supervisor"])
    req = await genv.request()
    await add_draft(genv, req)
    resp = await genv.decide(sam, req.id, "approve", reply_text=text)
    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert body["error"] == "reply_text_rejected"
    assert check in {f["check"] for f in body["findings"]}
    for f in body["findings"]:
        assert set(f) == {"check", "detail", "effect", "passage"}  # M7b.2
        assert (
            "lars.holm" not in f["detail"]
            and "DE89" not in f["detail"]
            and "31 12 34" not in f["detail"]
        )
    await untouched(genv, req)
    assert guard.calls == []  # the Haiku check is not asked about a text the code refused


async def test_the_senders_own_address_and_ours_are_not_other_parties(
    genv: Env, guard: RecordingReplyGuard
) -> None:
    sam = await genv.user(["supervisor"])
    req = await genv.request()
    await add_draft(genv, req)
    text = "We issue a credit note of EUR 1,150.00. Write to x@m54b.example or support@harborline.example."
    resp = await genv.decide(sam, req.id, "approve", reply_text=text)
    assert resp.status_code == 200, resp.text


# --- the Haiku check of a human's text is advisory ---------------------------------------------------------------------
async def test_a_clean_text_is_checked_by_the_guard_after_the_code_and_findings_do_not_block(
    genv: Env, guard: RecordingReplyGuard
) -> None:
    guard.findings = [ADVISORY]
    sam = await genv.user(["supervisor"])
    req = await genv.request()
    await add_draft(genv, req)
    resp = await genv.decide(sam, req.id, "approve", reply_text=CLEAN)
    assert resp.status_code == 200, resp.text  # advisory: the decision stands
    assert [(c["text"], c["ticket_id"], c["message_id"]) for c in guard.calls] == [
        (CLEAN, req.ticket_id, req.message_id)
    ]
    first, second = await drafts(genv, req)
    assert (second["version"], second["status"], second["body_text"]) == (2, "approved", CLEAN)
    (finding,) = stored_findings(second)
    assert (finding["check"], finding["detail"], finding["source"]) == (
        ADVISORY["check"],
        ADVISORY["detail"],
        "guard",
    )
    assert (first["status"], stored_findings(first)) == ("superseded", [])


async def test_the_findings_are_shown_in_the_approval_detail(
    genv: Env, guard: RecordingReplyGuard
) -> None:
    guard.findings = [ADVISORY]
    sam = await genv.user(["supervisor"])
    req = await genv.request()
    await add_draft(genv, req)
    assert (await genv.decide(sam, req.id, "approve", reply_text=CLEAN)).status_code == 200
    detail = (await genv.call(sam, "GET", f"/v1/approvals/{req.id}")).json()
    shown = detail["draft_reply"]
    assert shown["status"] == "approved" and shown["body_text"] == CLEAN
    assert [(f["check"], f["source"]) for f in shown["findings"]] == [
        ("unsupported_claim", "guard")
    ]


async def test_the_detail_of_an_agent_draft_carries_its_findings_too(genv: Env) -> None:
    from sqlalchemy import text

    sam = await genv.user(["supervisor"])
    req = await genv.request()
    await add_draft(genv, req)
    async with genv.owner.begin() as c:
        await c.execute(
            text("UPDATE app.reply_drafts SET findings = CAST(:f AS jsonb) WHERE message_id = :m"),
            {
                "f": json.dumps([{"check": "tone", "detail": "curt", "source": "guard"}]),
                "m": req.message_id,
            },
        )
    shown = (await genv.call(sam, "GET", f"/v1/approvals/{req.id}")).json()["draft_reply"]
    assert shown["findings"] == [{"check": "tone", "detail": "curt", "source": "guard"}]


async def test_an_unavailable_guard_is_one_advisory_finding_and_does_not_block(
    genv: Env, guard: RecordingReplyGuard
) -> None:
    guard.error = RuntimeError("provider down")
    sam = await genv.user(["supervisor"])
    req = await genv.request()
    await add_draft(genv, req)
    resp = await genv.decide(sam, req.id, "approve", reply_text=CLEAN)
    assert resp.status_code == 200, resp.text
    second = (await drafts(genv, req))[-1]
    assert second["status"] == "approved"
    assert [(f["check"], f["source"]) for f in stored_findings(second)] == [
        ("guard_unavailable", "guard")
    ]
    assert "provider down" not in json.dumps(
        stored_findings(second)
    )  # no exception text in a stored finding


async def test_a_guard_that_finds_nothing_stores_an_empty_list(
    genv: Env, guard: RecordingReplyGuard
) -> None:
    sam = await genv.user(["supervisor"])
    req = await genv.request()
    await add_draft(genv, req)
    assert (await genv.decide(sam, req.id, "approve", reply_text=CLEAN)).status_code == 200
    assert stored_findings((await drafts(genv, req))[-1]) == []
    assert len(guard.calls) == 1


async def test_without_a_reply_text_the_guard_is_not_asked(
    genv: Env, guard: RecordingReplyGuard
) -> None:
    sam = await genv.user(["supervisor"])
    req = await genv.request()
    await add_draft(genv, req)
    assert (await genv.decide(sam, req.id, "approve")).status_code == 200
    assert guard.calls == []


async def test_the_decision_event_still_records_that_the_text_was_edited_and_by_whom(
    genv: Env, guard: RecordingReplyGuard
) -> None:
    guard.findings = [ADVISORY]
    sam = await genv.user(["supervisor"])
    req = await genv.request()
    await add_draft(genv, req)
    assert (await genv.decide(sam, req.id, "approve", reply_text=CLEAN)).status_code == 200
    (event,) = await genv.events(req.ticket_id, "approval.decided")
    assert event["payload"]["reply_edited"] is True
    assert str(event["payload"]["user_id"]) == str(sam.id)
    second = (await drafts(genv, req))[-1]
    assert str(second["edited_by"]) == str(sam.id) and second["author"] == f"user:{sam.id}"


async def test_an_edit_with_a_text_the_code_accepts_is_also_checked_by_the_guard(
    genv: Env, guard: RecordingReplyGuard
) -> None:
    guard.findings = [ADVISORY]
    sam = await genv.user(["supervisor"])
    req = await genv.request()
    await add_draft(genv, req)
    resp = await genv.edit(
        sam,
        req,
        eur("900.00"),
        reply_text="Hello Anna, we credit EUR 900.00 because two cartons were repairable.",
    )
    assert resp.status_code == 200, resp.text
    assert len(guard.calls) == 1
    assert [f["source"] for f in stored_findings((await drafts(genv, req))[-1])] == ["guard"]
