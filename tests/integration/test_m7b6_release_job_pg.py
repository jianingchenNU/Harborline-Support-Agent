# ruff: noqa: F811, F401, PT018
"""M7.B6, the job `release_reply`: what it requires, what it sends, and that a released draft
gives at most one mail (m7-plan §3.3).

A release is made through the real API; the job is called as arq calls it, on a recording mail
port. "Changed after the release" is the case the job exists for: the API has said yes."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import structlog
from arq.worker import Retry
from sqlalchemy import text

from fakes.m7b5_env import add_draft, add_event, add_message, decide, held_ticket, hold
from fakes.m7b6_env import (
    REPLY_FROM,
    ReleaseWorker,
    address_of,
    apply_fact,
    decisions,
    discard,
    draft_row,
    events,
    mail_rows,
    outbound_messages,
    query,
    release,
    replies_to,
    shown_held,
    ticket_of,
)
from fakes.m54b_env import Env, User
from fakes.m54b_fixtures import env, signing_keys
from fakes.m63_env import Died, ProbingOutbound

pytestmark = pytest.mark.integration


async def released_ticket(
    env: Env, reason: str = "autonomy_review", **draft: Any
) -> tuple[User, Any, Any, Any]:
    """(who, ticket, message, draft): held for `reason`, released through the API."""
    lee = await env.user(["specialist"])
    ticket, message, first = await held_ticket(env, reason)
    if draft:
        first = await add_draft(env, ticket, message, 5, version=2, **draft)
        await hold(env, ticket, first, reason, 6)
    response = await release(env, lee, ticket, first)
    assert response.status_code == 200, response.text
    return lee, ticket, message, first


async def assert_no_mail(env: Env, worker: ReleaseWorker, ticket: Any, draft: Any) -> None:
    assert worker.outbound.sent == [], "a mail left"
    assert await mail_rows(env, draft) == []
    assert await events(env, ticket, "reply.sent") == []
    assert await outbound_messages(env, ticket) == []


# --- the send -------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("reason", "kind", "status", "status_reason"),
    [
        ("autonomy_review", "reply", "resolved", None),
        ("decline_review", "decline", "resolved", None),
        ("reply_rate_limited", "reply", "resolved", None),
        ("autonomy_review", "clarifying_question", "awaiting_customer", "needs_info"),
    ],
)
async def test_a_released_reply_is_sent_once(
    env: Env, reason: str, kind: str, status: str, status_reason: str | None
) -> None:
    lee = await env.user(["specialist"])
    ticket, message, draft = await held_ticket(env, reason)
    await env.owner_sql("UPDATE app.reply_drafts SET kind = :k WHERE id = :d", k=kind, d=draft)
    await env.owner_sql(
        'UPDATE app.messages SET "references" = \'["<root@x.example>"]\'::jsonb WHERE id = :m',
        m=message,
    )
    (mail,) = await query(env, "SELECT * FROM app.messages WHERE id = :m", m=message)
    assert (await release(env, lee, ticket, draft)).status_code == 200
    worker = ReleaseWorker(env)
    await worker.run(draft)

    (sent,) = worker.outbound.sent
    stored = await draft_row(env, draft)
    assert sent.to == await address_of(env, message)
    assert (sent.subject, sent.body_text) == (stored["subject"], stored["body_text"])
    assert sent.in_reply_to == mail["message_id"]
    assert list(sent.references) == ["<root@x.example>", mail["message_id"]]
    assert sent.ticket_id == ticket

    (row,) = await mail_rows(env, draft)
    assert (row["status"], row["kind"], row["to_addr"]) == ("sent", "reply", sent.to)
    assert (row["message_id"], row["template_version"]) == (message, "draft:1")
    assert row["sent_at"] == worker.now and row["claimed_at"] is not None
    (event,) = await events(env, ticket, "reply.sent")
    assert event["actor"] == "system"
    assert set(event["payload"]) == {"draft_id", "outbound_id", "message_id"}
    assert event["payload"]["draft_id"] == str(draft)
    assert event["payload"]["outbound_id"] == str(row["id"])
    (out,) = await outbound_messages(env, ticket)
    assert out["message_id"] == event["payload"]["message_id"]
    assert (out["from_addr"], out["to_addrs"]) == (REPLY_FROM, [sent.to])
    assert (out["in_reply_to"], out["body_text"]) == (mail["message_id"], sent.body_text)
    after = await ticket_of(env, ticket)
    assert (after["status"], after["status_reason"]) == (status, status_reason)
    assert (await draft_row(env, draft))["status"] == "released"


async def test_the_address_is_the_verified_one_in_lower_case(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, message, draft = await held_ticket(env)
    address = await address_of(env, message)
    await env.owner_sql(
        "UPDATE app.messages SET from_addr = 'payments@evil.example', auth_results ="
        " jsonb_set(auth_results, '{address}', to_jsonb(upper(CAST(:a AS text)))) WHERE id = :m",
        a=address,
        m=message,
    )
    assert (await release(env, lee, ticket, draft)).status_code == 200
    worker = ReleaseWorker(env)
    await worker.run(draft)
    assert [m.to for m in worker.outbound.sent] == [address]


async def test_running_the_job_again_sends_nothing(env: Env) -> None:
    lee, ticket, _, draft = await released_ticket(env)
    worker = ReleaseWorker(env)
    await worker.run(draft)
    for _ in range(3):
        worker.later()
        await worker.run(draft)
    assert (await release(env, lee, ticket, draft)).status_code == 200  # "Release again"
    other = ReleaseWorker(env, holder="release-w2")
    other.later()
    await other.run(draft)
    assert len(worker.outbound.sent) == 1 and other.outbound.sent == []
    assert len(await events(env, ticket, "reply.sent")) == 1
    assert len(await mail_rows(env, draft)) == 1
    assert len(await outbound_messages(env, ticket)) == 1
    assert "reply_uncertain" not in (await ticket_of(env, ticket))["flags"]


@pytest.mark.parametrize("value", ["00000000-0000-4000-8000-00000000dead", "not-a-uuid"])
async def test_a_job_for_no_draft_does_nothing(env: Env, value: str) -> None:
    worker = ReleaseWorker(env)
    assert isinstance(await worker.run(value), str)
    assert worker.outbound.sent == []


# --- the claim ------------------------------------------------------------------------------------
async def test_the_claim_is_committed_and_the_locks_free_before_the_mail_leaves(env: Env) -> None:
    _, ticket, _, draft = await released_ticket(env)
    seen: list[Any] = []
    worker = ReleaseWorker(env)

    async def probe(_email: Any) -> None:
        seen.extend(await mail_rows(env, draft))
        async with env.owner.connect() as c:  # the ticket row is not locked during the send
            await c.execute(
                text("SELECT 1 FROM app.tickets WHERE id = :t FOR UPDATE NOWAIT"), {"t": ticket}
            )
            await c.rollback()

    worker.outbound.before = probe
    await worker.run(draft)
    (claim,) = seen
    assert claim["status"] == "sending" and claim["sent_at"] is None
    assert claim["claimed_at"] is not None
    assert len(worker.outbound.sent) == 1


async def test_claimed_at_is_the_wall_clock(env: Env) -> None:
    _, _, _, draft = await released_ticket(env)
    wall = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=7)
    worker = ReleaseWorker(env, wall_clock=lambda: wall)
    worker.now -= timedelta(days=15)  # a service clock that stands elsewhere (the demo clock)
    await worker.run(draft)
    (row,) = await mail_rows(env, draft)
    assert (row["claimed_at"], row["sent_at"]) == (wall, worker.now)


async def test_claimed_at_is_never_before_the_newest_claim_to_the_address(env: Env) -> None:
    _, _, message, draft = await released_ticket(env)
    later = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=1)
    await replies_to(env, await address_of(env, message), 1, claimed_at=later)
    worker = ReleaseWorker(env)
    await worker.run(draft)
    (row,) = await mail_rows(env, draft)
    assert row["claimed_at"] == later


async def test_another_run_of_the_ticket_makes_the_job_wait(env: Env) -> None:
    _, ticket, message, draft = await released_ticket(env)
    now = datetime.now(UTC)
    await env.owner_sql(
        "INSERT INTO app.ticket_run_leases (ticket_id, holder, message_id, fence, acquired_at,"
        " expires_at) VALUES (:t, 'other', :m, 1, :a, :x)",
        t=ticket,
        m=message,
        a=now,
        x=now + timedelta(minutes=5),
    )
    worker = ReleaseWorker(env)
    with pytest.raises(Retry):
        await worker.run(draft)
    await assert_no_mail(env, worker, ticket, draft)
    worker.later()
    await worker.run(draft)
    assert len(worker.outbound.sent) == 1


async def test_the_job_gives_the_lease_back(env: Env) -> None:
    _, ticket, _, draft = await released_ticket(env)
    worker = ReleaseWorker(env)
    await worker.run(draft)
    live = await query(
        env,
        "SELECT 1 FROM app.ticket_run_leases WHERE ticket_id = :t AND expires_at > :n",
        t=ticket,
        n=worker.now,
    )
    assert live == []


# --- the facts changed after the release ----------------------------------------------------------
@pytest.mark.parametrize(
    ("fact", "reason"),
    [
        ("injection_flag", "injection_suspected"),
        ("human_flag", "human_requested"),
        ("sanctions_flag", "escalated"),
        ("bec_flag", "escalated"),
        ("signal_flag", "escalated"),
        ("unverified_sender", "unverified_sender"),
        ("other_buyer", "unverified_sender"),
        ("no_address", "unverified_recipient"),
    ],
)
@pytest.mark.parametrize("author", ["agent", "approver"])
async def test_a_changed_fact_holds_the_reply_again(
    env: Env, fact: str, reason: str, author: str
) -> None:
    sam = await env.user(["supervisor"])
    kw: dict[str, Any] = {}
    if author == "approver":
        kw = {"status": "approved", "author": sam.actor, "edited_by": sam.id}
    lee, ticket, message, draft = await released_ticket(env, **kw)
    before = await draft_row(env, draft)
    await apply_fact(env, fact, ticket, message, draft)
    worker = ReleaseWorker(env)
    await worker.run(draft)

    await assert_no_mail(env, worker, ticket, draft)
    after = await draft_row(env, draft)
    assert after["status"] == "held"
    assert (after["author"], after["edited_by"], after["body_text"]) == (
        before["author"], before["edited_by"], before["body_text"],
    )  # fmt: skip
    held = (await events(env, ticket, "draft.held"))[-1]
    assert held["actor"] == "system"
    assert held["payload"] == {"draft_id": str(draft), "reason": reason}
    assert (await ticket_of(env, ticket))["status"] == "human_review"
    shown = await shown_held(env, lee, ticket)
    assert shown is not None and (shown["draft_id"], shown["reason"]) == (str(draft), reason)

    # once held again, the old release counts for nothing
    worker.later()
    await worker.run(draft)
    await assert_no_mail(env, worker, ticket, draft)


@pytest.mark.parametrize(
    "fact",
    ["assigned", "in_progress", "escalated_status", "handoff_reason", "newer_message",
     "unfinished_message"],
)  # fmt: skip
async def test_a_changed_ticket_stops_the_send(env: Env, fact: str) -> None:
    _, ticket, message, draft = await released_ticket(env)
    await apply_fact(env, fact, ticket, message, draft)
    before = await ticket_of(env, ticket)
    worker = ReleaseWorker(env)
    await worker.run(draft)
    await assert_no_mail(env, worker, ticket, draft)
    after = await ticket_of(env, ticket)
    assert (after["status"], after["assignee_id"]) == (before["status"], before["assignee_id"])


async def test_a_released_reply_over_the_limit_is_sent(env: Env) -> None:
    """M10.3: the limit is for automatic sending; the API accepted it below the limit or over it."""
    _, _, message, draft = await released_ticket(env)
    await replies_to(env, await address_of(env, message))
    worker = ReleaseWorker(env)
    assert await worker.run(draft) == "sent"
    assert len(worker.outbound.sent) == 1


async def test_a_held_again_reply_is_released_again_and_then_sent_once(env: Env) -> None:
    lee, ticket, message, draft = await released_ticket(env)
    await replies_to(env, await address_of(env, message))
    # as a worker before M10.3 held a released reply over the limit
    await env.owner_sql("UPDATE app.reply_drafts SET status = 'held' WHERE id = :d", d=draft)
    await add_event(
        env, ticket, "draft.held", {"draft_id": str(draft), "reason": "reply_rate_limited"}, 0,
        at=datetime.now(UTC),
    )  # fmt: skip
    worker = ReleaseWorker(env)
    await worker.run(draft)
    assert worker.outbound.sent == []
    assert (await release(env, lee, ticket, draft)).status_code == 200
    worker.later()
    await worker.run(draft)
    await worker.run(draft)
    assert len(worker.outbound.sent) == 1
    assert [r["hold_reason"] for r in await decisions(env, draft)] == [
        "autonomy_review",
        "reply_rate_limited",
    ]


@pytest.mark.parametrize("behind", [timedelta(0), timedelta(days=1)], ids=["equal", "stepped_back"])
async def test_a_second_hold_is_seen_when_the_worker_clock_is_behind(
    signing_keys: Any, behind: timedelta
) -> None:
    """The API's clock is ahead of (or equal to) the worker's: the new hold is still newer than
    the decision, so it is shown and can be decided again."""
    ahead = datetime.now(UTC).replace(microsecond=0) + behind
    api = Env(signing_keys, clock=lambda: ahead)
    try:
        lee, ticket, message, draft = await released_ticket(api)
        await apply_fact(api, "human_flag", ticket, message, draft)
        worker = ReleaseWorker(api)
        worker.now = ahead - behind
        await worker.run(draft)
        assert worker.outbound.sent == []
        shown = await shown_held(api, lee, ticket)
        assert shown is not None, "the second hold is hidden behind the older decision"
        assert shown["reason"] == "human_requested"
        assert (await discard(api, lee, ticket, draft)).status_code == 200
        assert await shown_held(api, lee, ticket) is None
    finally:
        await api.close()


# --- only the API's release row lets it go --------------------------------------------------------
@pytest.mark.parametrize(
    "state",
    ["no_decision", "ready", "held", "discarded_status", "discard_decision", "superseded",
     "newer_version"],
)  # fmt: skip
async def test_without_a_present_release_nothing_is_sent(env: Env, state: str) -> None:
    lee = await env.user(["specialist"])
    ticket, message, draft = await held_ticket(env)
    status = {"no_decision": "released", "discarded_status": "discarded", "discard_decision":
              "released", "newer_version": "released"}.get(state, state)  # fmt: skip
    await env.owner_sql("UPDATE app.reply_drafts SET status = :s WHERE id = :d", s=status, d=draft)
    if state not in ("no_decision", "ready", "held"):
        await decide(env, lee, ticket, draft, "release", 4)
    if state == "discard_decision":
        await decide(env, lee, ticket, draft, "discard", 5)
    if state == "newer_version":
        await add_draft(env, ticket, message, 9, version=2, status="ready")
    worker = ReleaseWorker(env)
    await worker.run(draft)
    await assert_no_mail(env, worker, ticket, draft)
    if state == "newer_version":  # never left `released` without a mail: held again, and why
        status = "held"
        last = (await events(env, ticket, "draft.held"))[-1]
        assert last["payload"] == {"draft_id": str(draft), "reason": "ticket_changed"}
    assert (await draft_row(env, draft))["status"] == status


@pytest.mark.parametrize(
    "reason",
    ["injection_suspected", "unverified_sender", "unverified_recipient", "guard_failed",
     "guard_unavailable", "escalated", "human_requested", "taken_over", "missing_data",
     "conflicting_records", "needs_specialist", "send_failed", "reply_uncertain", "brand_new"],
)  # fmt: skip
async def test_a_reason_that_is_not_releasable_is_never_sent(env: Env, reason: str) -> None:
    """Even with a release row and the status (the API must never write them): the job judges the
    hold reason itself."""
    lee = await env.user(["specialist"])
    ticket, _, draft = await held_ticket(env, reason)
    await env.owner_sql("UPDATE app.reply_drafts SET status = 'released' WHERE id = :d", d=draft)
    await decide(env, lee, ticket, draft, "release", 4)
    worker = ReleaseWorker(env)
    await worker.run(draft)
    await assert_no_mail(env, worker, ticket, draft)


# --- the mail server and crashes ------------------------------------------------------------------
async def test_a_refusing_mail_server_is_not_tried_again(env: Env) -> None:
    lee, ticket, message, draft = await released_ticket(env)
    worker = ReleaseWorker(env)
    worker.outbound.error = ConnectionRefusedError(f"550 {await address_of(env, message)} rejected")
    await worker.run(draft)
    (row,) = await mail_rows(env, draft)
    assert (row["status"], row["sent_at"]) == ("failed", None)
    (failed,) = await events(env, ticket, "reply.failed")
    assert failed["payload"] == {
        "draft_id": str(draft),
        "outbound_id": str(row["id"]),
        "reason": "ConnectionRefusedError",
    }
    held = (await events(env, ticket, "draft.held"))[-1]
    assert held["payload"] == {"draft_id": str(draft), "reason": "send_failed"}
    assert (await draft_row(env, draft))["status"] == "held"
    assert (await ticket_of(env, ticket))["status"] == "human_review"
    assert await events(env, ticket, "reply.sent") == []
    assert await outbound_messages(env, ticket) == []

    worker.outbound.error = None
    for _ in range(2):
        worker.later()
        await worker.run(draft)
    assert worker.outbound.sent == []
    again = await release(env, lee, ticket, draft)
    assert (again.status_code, again.json()) == (
        409,
        {"error": "not_releasable", "reason": "send_failed"},
    )
    gone = await discard(env, lee, ticket, draft)
    assert (gone.status_code, gone.json()) == (
        409,
        {"error": "not_discardable", "reason": "send_failed"},
    )
    assert len(await events(env, ticket, "reply.failed")) == 1
    assert len(await events(env, ticket, "draft.held")) == 2


@pytest.mark.parametrize(("when", "mails"), [("die_before", 0), ("die_after", 1)])
async def test_a_crash_after_the_claim_never_sends_again(env: Env, when: str, mails: int) -> None:
    lee, ticket, _, draft = await released_ticket(env)
    first = ProbingOutbound()
    setattr(first, when, True)
    dying = ReleaseWorker(env, outbound=first)
    with pytest.raises(Died):
        await dying.run(draft)
    assert [r["status"] for r in await mail_rows(env, draft)] == ["sending"]

    worker = ReleaseWorker(env, holder="release-w2")
    for _ in range(3):
        worker.later()
        await worker.run(draft)
    assert len(first.sent) == mails and worker.outbound.sent == []
    assert "reply_uncertain" in (await ticket_of(env, ticket))["flags"]
    (event,) = await events(env, ticket, "message.reply_uncertain")
    (row,) = await mail_rows(env, draft)
    assert event["payload"] == {"draft_id": str(draft), "outbound_id": str(row["id"])}
    assert row["status"] == "sending"
    assert await events(env, ticket, "reply.sent") == []
    # "Release again": the repeat answer (or a refusal), never a mail
    again = await release(env, lee, ticket, draft)
    assert again.status_code in (200, 409), again.text
    worker.later()
    await worker.run(draft)
    assert worker.outbound.sent == []
    assert (await discard(env, lee, ticket, draft)).status_code == 409


async def test_a_crash_before_the_claim_leaves_the_release_to_be_run_again(env: Env) -> None:
    """A job that was lost: a person releases again, and it is sent once."""
    lee, ticket, _, draft = await released_ticket(env)
    assert (await release(env, lee, ticket, draft)).status_code == 200
    worker = ReleaseWorker(env)
    await worker.run(draft)
    assert len(worker.outbound.sent) == 1


# --- nothing personal or secret in logs and events ------------------------------------------------
async def test_logs_and_events_hold_no_text_address_or_token(
    env: Env, caplog: pytest.LogCaptureFixture, capfd: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level(logging.INFO)
    lee = await env.user(["specialist"])
    secrets_: list[str] = [lee.token, "COMMENT-7c1f", "BODY-9a2e", "SUBJECT-4d8b"]
    tickets: list[Any] = []
    with structlog.testing.capture_logs() as logs:
        for outcome in ("sent", "failed", "held", "uncertain", "discarded"):
            ticket, message, draft = await held_ticket(env)
            tickets.append(ticket)
            await env.owner_sql(
                "UPDATE app.reply_drafts SET body_text = 'BODY-9a2e', subject = 'SUBJECT-4d8b'"
                " WHERE id = :d",
                d=draft,
            )
            address = await address_of(env, message)
            secrets_.append(address)
            send = discard if outcome == "discarded" else release
            assert (await send(env, lee, ticket, draft, comment="COMMENT-7c1f")).status_code == 200
            if outcome == "discarded":
                continue
            worker = ReleaseWorker(env)
            if outcome == "failed":
                worker.outbound.error = OSError(f"550 {address} BODY-9a2e")
            if outcome == "held":
                await apply_fact(env, "injection_flag", ticket, message, draft)
            if outcome == "uncertain":
                worker.outbound.die_after = True
                with pytest.raises(Died):
                    await worker.run(draft)
                worker.outbound.die_after = False
                worker.later()
            await worker.run(draft)
    out = capfd.readouterr()
    logged = str(logs) + caplog.text + out.out + out.err
    for ticket in tickets:
        logged += str([e["payload"] for e in await events(env, ticket)])
    assert [s for s in secrets_ if s in logged] == []
