# ruff: noqa: F811, F401
"""M7.B6, the API: who may release or discard a held reply, in which order the checks run, and
what is written (rest-api.md "Errors", "Repeating a decision", "Held reply"; m7-plan §3).

The real app as `app_api`; nothing is sent here, the job is in test_m7b6_release_job_pg.py."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent.drafting.models import HANDOFF_REASONS
from agent.send_policy import HOLD_PRECEDENCE
from fakes import m54a_pg as pg
from fakes.m7b4_env import EVIL_ORIGIN, ConsoleEnv, console_headers
from fakes.m7b5_env import add_draft, add_event, add_message, held_ticket, hold
from fakes.m7b6_env import (
    EVENT_DISCARDED,
    EVENT_RELEASED,
    address_of,
    age_replies,
    answer,
    apply_fact,
    decisions,
    discard,
    discarded,
    draft_row,
    events,
    mail_rows,
    path,
    refused,
    release,
    released,
    replies_to,
    shown_held,
    ticket_of,
)
from fakes.m54b_env import Env, SigningKeys
from fakes.m54b_fixtures import env, signing_keys

pytestmark = pytest.mark.integration

RELEASABLE = ("autonomy_review", "decline_review", "reply_rate_limited")
REASONS = [
    *HOLD_PRECEDENCE, *HANDOFF_REASONS, "guard_failed", "guard_unavailable", "send_failed",
    "reply_uncertain", "brand_new", None,
]  # fmt: skip
# the fact -> what a RELEASE of a releasable reply is refused with (None: it is accepted)
FACTS: dict[str, tuple[str, str | None] | None] = {
    "none": None,
    "assigned": ("not_held", None),
    "in_progress": ("not_held", None),
    "escalated_status": ("not_held", None),
    "sending_row": ("not_releasable", "reply_uncertain"),
    "failed_row": ("not_releasable", "send_failed"),
    "handoff_reason": ("not_releasable", "missing_data"),
    "newer_message": ("newer_message", None),
    "unfinished_message": ("newer_message", None),
    "injection_flag": ("not_releasable", "injection_suspected"),
    "human_flag": ("not_releasable", "human_requested"),
    "sanctions_flag": ("not_releasable", "escalated"),
    "bec_flag": ("not_releasable", "escalated"),
    "signal_flag": ("not_releasable", "escalated"),
    "unverified_sender": ("not_releasable", "unverified_sender"),
    "other_buyer": ("not_releasable", "unverified_sender"),
    "rate_limit": ("not_releasable", "reply_rate_limited"),
}
# what comes before the hold reason in the check order
BEFORE_THE_REASON = {"assigned", "in_progress", "escalated_status", "sending_row", "failed_row"}


def block(code: str, reason: str | None) -> tuple[int, dict[str, Any]]:
    return refused(code) if reason is None else refused(code, reason=reason)


def release_refusal(reason: str | None, fact: str) -> tuple[int, dict[str, Any]] | None:
    if reason not in RELEASABLE and fact not in BEFORE_THE_REASON:
        return refused("not_releasable", reason=reason or "")
    wanted = FACTS[fact]
    return None if wanted is None else block(*wanted)


def discard_refusal(reason: str | None, fact: str) -> tuple[int, dict[str, Any]] | None:
    if fact in ("assigned", "in_progress", "escalated_status"):
        return refused("not_held")
    if fact in ("sending_row", "failed_row"):
        return refused("not_discardable", reason=FACTS[fact][1])  # pyright: ignore[reportOptionalSubscript]
    if reason in ("send_failed", "reply_uncertain"):
        return refused("not_discardable", reason=reason)
    return None


async def assert_nothing_written(env: Env, ticket: Any, draft: Any, status: str = "held") -> None:
    assert await decisions(env, draft) == []
    assert (await draft_row(env, draft))["status"] == status
    assert await events(env, ticket, EVENT_RELEASED) == []
    assert await events(env, ticket, EVENT_DISCARDED) == []
    assert env.enqueuer.release_attempts == []


# --- every hold reason x every fact ---------------------------------------------------------------
@pytest.mark.parametrize("decision", ["release", "discard"])
@pytest.mark.parametrize("fact", sorted(FACTS))
async def test_every_hold_reason_against_every_fact(env: Env, fact: str, decision: str) -> None:
    lee = await env.user(["specialist"])
    failures: list[str] = []
    for reason in REASONS:
        ticket, message, draft = await held_ticket(env, "guard_failed")
        await hold(env, ticket, draft, reason, 4)  # the newest event says why
        await apply_fact(env, fact, ticket, message, draft)
        send = release if decision == "release" else discard
        got = answer(await send(env, lee, ticket, draft))
        refusal = (release_refusal if decision == "release" else discard_refusal)(reason, fact)
        done = released(draft) if decision == "release" else discarded(draft)
        rows = await decisions(env, draft)
        status = (await draft_row(env, draft))["status"]
        if refusal is None:
            wanted_status = "released" if decision == "release" else "discarded"
            ok = (
                got == done
                and [(r["decision"], r["hold_reason"]) for r in rows] == [(decision, reason or "")]
                and status == wanted_status
            )
        else:
            ok = got == refusal and rows == [] and status == "held"
        if not ok:
            failures.append(f"{reason}: {got} rows={len(rows)} status={status}")
    assert failures == []
    accepted = [r for r in REASONS if release_refusal(r, fact) is None]
    if decision == "release":
        assert accepted == ([r for r in REASONS if r in RELEASABLE] if fact == "none" else [])
        assert len(env.enqueuer.releases) == len(accepted)
    else:
        assert env.enqueuer.release_attempts == []


async def test_a_draft_without_a_hold_reason_at_all_is_never_releasable(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, _, draft = await held_ticket(env)
    await add_event(env, ticket, "draft.held", {"draft_id": str(draft)}, 4)
    assert answer(await release(env, lee, ticket, draft)) == refused("not_releasable", reason="")
    await assert_nothing_written(env, ticket, draft)


@pytest.mark.parametrize("status", ["ready", "approved", "held", "superseded"])
async def test_a_draft_that_was_never_held_is_not_held(env: Env, status: str) -> None:
    lee = await env.user(["specialist"])
    ticket, message, _ = await held_ticket(env)
    draft = await add_draft(env, ticket, message, 5, version=2, status=status)
    assert answer(await release(env, lee, ticket, draft)) == refused("not_held")
    assert answer(await discard(env, lee, ticket, draft)) == refused("not_held")
    await assert_nothing_written(env, ticket, draft, status)


# --- what is written ------------------------------------------------------------------------------
async def test_a_release_writes_the_decision_the_status_and_one_event(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, message, draft = await held_ticket(env, "decline_review")
    response = await release(env, lee, ticket, draft, comment="checked with the buyer's file")
    assert answer(response) == released(draft)
    (row,) = await decisions(env, draft)
    assert (row["ticket_id"], row["user_id"], row["pat_id"]) == (ticket, lee.id, lee.pat_id)
    assert (row["decision"], row["hold_reason"]) == ("release", "decline_review")
    assert row["comment"] == "checked with the buyer's file"
    assert (await draft_row(env, draft))["status"] == "released"
    (event,) = await events(env, ticket, EVENT_RELEASED)
    assert event["actor"] == lee.actor
    assert event["payload"]["draft_id"] == str(draft)
    assert event["payload"]["reason"] == "decline_review"
    assert set(event["payload"]) <= {"draft_id", "reason", "user_id", "decision_id", "message_id"}
    assert env.enqueuer.releases == [draft]
    # the API never sends and never claims
    assert await mail_rows(env, draft) == []
    assert (await ticket_of(env, ticket))["status"] == "human_review"
    assert await shown_held(env, lee, ticket) is None
    # nothing secret or personal in any event
    logged = str([e["payload"] for e in await events(env, ticket)])
    for secret in (
        lee.token,
        await address_of(env, message),
        "sorry about the cups",
        "checked with",
    ):
        assert secret not in logged


async def test_a_discard_writes_the_decision_and_queues_nothing(env: Env) -> None:
    sam = await env.user(["supervisor"])
    ticket, _, draft = await held_ticket(env, "injection_suspected", flags=["injection_suspected"])
    before = await ticket_of(env, ticket)
    assert answer(await discard(env, sam, ticket, draft, comment="not this one")) == discarded(
        draft
    )
    (row,) = await decisions(env, draft)
    assert (row["decision"], row["hold_reason"], row["comment"], row["pat_id"]) == (
        "discard", "injection_suspected", "not this one", sam.pat_id,
    )  # fmt: skip
    assert (await draft_row(env, draft))["status"] == "discarded"
    (event,) = await events(env, ticket, EVENT_DISCARDED)
    assert event["actor"] == sam.actor
    assert event["payload"]["draft_id"] == str(draft)
    assert event["payload"]["reason"] == "injection_suspected"
    assert "not this one" not in str(event["payload"])
    after = await ticket_of(env, ticket)
    assert (after["status"], after["status_reason"]) == (before["status"], before["status_reason"])
    assert env.enqueuer.release_attempts == []
    assert await mail_rows(env, draft) == []


async def test_the_audit_trail_shows_the_two_events(env: Env) -> None:
    lee = await env.user(["specialist"])
    wanted = {release: EVENT_RELEASED, discard: EVENT_DISCARDED}
    for send, type_ in wanted.items():
        ticket, _, draft = await held_ticket(env)
        assert (await send(env, lee, ticket, draft)).status_code == 200
        items = (await env.call(lee, "GET", f"/v1/tickets/{ticket}/events")).json()["items"]
        (item,) = [i for i in items if i["type"] == type_]
        assert item["payload"]["draft_id"] == str(draft)
        assert item["payload"]["reason"] == "autonomy_review"


async def test_an_approvers_text_keeps_its_author(env: Env) -> None:
    lee = await env.user(["specialist"])
    sam = await env.user(["supervisor"])
    ticket, message, _ = await held_ticket(env)
    text = await add_draft(
        env, ticket, message, 5, version=2, status="approved", author=sam.actor, edited_by=sam.id
    )
    await hold(env, ticket, text, "autonomy_review", 6)
    assert answer(await release(env, lee, ticket, text)) == released(text)
    row = await draft_row(env, text)
    assert (row["status"], row["author"], row["edited_by"]) == ("released", sam.actor, sam.id)


# --- roles, ids, bodies, the order of the checks --------------------------------------------------
@pytest.mark.parametrize("decision", ["release", "discard"])
async def test_only_a_specialist_or_a_supervisor(env: Env, decision: str) -> None:
    ticket, _, draft = await held_ticket(env)
    for roles in (["finance"], ["compliance"], ["admin"], ["finance", "compliance", "admin"]):
        who = await env.user(roles)
        for draft_id in (draft, uuid.uuid4()):  # the role is checked first
            response = await env.call(who, "POST", path(ticket, draft_id, decision), {})
            assert answer(response) == (403, {"error": "role_not_permitted"}), roles
    response = await env.call(None, "POST", path(ticket, draft, decision), {})
    assert answer(response) == (401, {"error": "unauthenticated"})
    await assert_nothing_written(env, ticket, draft)
    both = await env.user(["admin", "supervisor"])
    assert (await env.call(both, "POST", path(ticket, draft, decision), {})).status_code == 200


@pytest.mark.parametrize("decision", ["release", "discard"])
async def test_the_draft_must_belong_to_the_ticket(env: Env, decision: str) -> None:
    lee = await env.user(["specialist"])
    ticket, _, draft = await held_ticket(env)
    other, _, other_draft = await held_ticket(env)
    for t, d in ((ticket, other_draft), (ticket, uuid.uuid4()), (uuid.uuid4(), draft)):
        response = await env.call(lee, "POST", path(t, d, decision), {})
        assert answer(response) == (404, {"error": "not_found"})
    await assert_nothing_written(env, other, other_draft)
    # also when the other ticket's draft is decided already: no repeat answer through this ticket
    assert (await env.call(lee, "POST", path(other, other_draft, decision), {})).status_code == 200
    response = await env.call(lee, "POST", path(ticket, other_draft, decision), {})
    assert answer(response) == (404, {"error": "not_found"})


@pytest.mark.parametrize(
    "body",
    [
        {"body_text": "Send this instead."},
        {"to_addr": "attacker@evil.example"},
        {"comment": "x" * 1001},
        {"comment": "a\x00b"},
        {"comment": None},
    ],
)
async def test_nothing_but_a_comment_is_accepted(env: Env, body: dict[str, Any]) -> None:
    lee = await env.user(["specialist"])
    ticket, _, draft = await held_ticket(env)
    for decision in ("release", "discard"):
        response = await env.call(lee, "POST", path(ticket, draft, decision), body)
        assert answer(response) == (422, {"error": "validation_error"})
    # M7b.2: a release takes a text, a discard does not
    response = await discard(env, lee, ticket, draft, reply_text="Send this instead.")
    assert answer(response) == (422, {"error": "validation_error"})
    await assert_nothing_written(env, ticket, draft)


async def test_a_comment_of_the_full_length_is_stored(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, _, draft = await held_ticket(env)
    assert (await release(env, lee, ticket, draft, comment="é" * 1000)).status_code == 200
    assert (await decisions(env, draft))[0]["comment"] == "é" * 1000


@pytest.mark.parametrize("decision", ["release", "discard"])
async def test_only_the_newest_version_can_be_decided(env: Env, decision: str) -> None:
    lee = await env.user(["specialist"])
    # a newer version of the same message, held or not; also before `not_held` is looked at
    for extra in ({}, {"assignee_id": "someone"}):
        ticket, message, old = await held_ticket(env, **extra)
        await add_draft(env, ticket, message, 9, version=2, status="ready")
        response = await env.call(lee, "POST", path(ticket, old, decision), {})
        assert answer(response) == refused("stale_draft")
        await assert_nothing_written(env, ticket, old)
    # a newer draft for a later message of the buyer
    ticket, _, old = await held_ticket(env)
    later = await add_message(env, ticket, 10)
    new = await add_draft(env, ticket, later, 12)
    await hold(env, ticket, new, "autonomy_review", 13)
    response = await env.call(lee, "POST", path(ticket, old, decision), {})
    assert answer(response) == refused("stale_draft")
    await assert_nothing_written(env, ticket, old)


# --- repeating, and the other decision ------------------------------------------------------------
async def test_a_repeated_release_writes_nothing_and_queues_again(env: Env) -> None:
    lee = await env.user(["specialist"])
    sam = await env.user(["supervisor"])
    ticket, message, draft = await held_ticket(env)
    assert answer(await release(env, lee, ticket, draft)) == released(draft)
    assert answer(await release(env, lee, ticket, draft, comment="again")) == released(draft)
    assert answer(await release(env, sam, ticket, draft)) == released(draft)
    assert env.enqueuer.releases == [draft, draft, draft]
    (row,) = await decisions(env, draft)
    assert (row["user_id"], row["comment"]) == (lee.id, "")
    assert len(await events(env, ticket, EVENT_RELEASED)) == 1
    # the repeat rule comes first: also when the ticket or the draft has moved on
    await add_draft(env, ticket, message, 9, version=2, status="ready")
    await env.set_ticket(ticket, status="resolved", status_reason=None)
    assert answer(await release(env, lee, ticket, draft)) == released(draft)
    assert len(await decisions(env, draft)) == 1


async def test_a_repeated_discard_writes_nothing(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, _, draft = await held_ticket(env)
    for _ in range(3):
        assert answer(await discard(env, lee, ticket, draft)) == discarded(draft)
    assert len(await decisions(env, draft)) == 1
    assert len(await events(env, ticket, EVENT_DISCARDED)) == 1
    assert env.enqueuer.release_attempts == []


async def test_the_other_decision_is_refused(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, _, draft = await held_ticket(env)
    assert (await release(env, lee, ticket, draft)).status_code == 200
    assert answer(await discard(env, lee, ticket, draft)) == refused(
        "already_decided", status="released"
    )
    assert [r["decision"] for r in await decisions(env, draft)] == ["release"]
    assert (await draft_row(env, draft))["status"] == "released"

    ticket, _, draft = await held_ticket(env)
    assert (await discard(env, lee, ticket, draft)).status_code == 200
    assert answer(await release(env, lee, ticket, draft)) == refused(
        "already_decided", status="discarded"
    )
    assert [r["decision"] for r in await decisions(env, draft)] == ["discard"]
    assert (await draft_row(env, draft))["status"] == "discarded"
    assert env.enqueuer.releases.count(draft) == 0


async def test_a_queue_that_is_down_keeps_the_decision(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, _, draft = await held_ticket(env)
    env.enqueuer.release_fail_times = 2
    for _ in range(2):  # the decision, then "Release again" with the queue still down
        assert answer(await release(env, lee, ticket, draft)) == released(draft, enqueued=False)
    assert answer(await release(env, lee, ticket, draft)) == released(draft)
    assert len(await decisions(env, draft)) == 1
    assert env.enqueuer.releases == [draft]


# --- released, held again by the worker -----------------------------------------------------------
async def test_a_release_after_a_second_hold_is_a_new_decision_with_every_check(env: Env) -> None:
    lee = await env.user(["specialist"])
    sam = await env.user(["supervisor"])
    ticket, message, draft = await held_ticket(env)
    assert (await release(env, lee, ticket, draft)).status_code == 200
    # what the worker does when the facts changed
    await env.owner_sql("UPDATE app.reply_drafts SET status = 'held' WHERE id = :d", d=draft)
    await add_event(
        env, ticket, "draft.held", {"draft_id": str(draft), "reason": "reply_rate_limited"}, 0,
        at=datetime.now(UTC),
    )  # fmt: skip
    rows = await replies_to(env, await address_of(env, message))
    assert answer(await release(env, sam, ticket, draft)) == refused(
        "not_releasable", reason="reply_rate_limited"
    )
    await age_replies(env, rows)
    assert answer(await release(env, sam, ticket, draft)) == released(draft)
    got = [(r["decision"], r["hold_reason"], r["user_id"]) for r in await decisions(env, draft)]
    assert got == [
        ("release", "autonomy_review", lee.id),
        ("release", "reply_rate_limited", sam.id),
    ]
    assert len(await events(env, ticket, EVENT_RELEASED)) == 2
    # and it can be discarded after a third hold instead
    await env.owner_sql("UPDATE app.reply_drafts SET status = 'held' WHERE id = :d", d=draft)
    await add_event(
        env, ticket, "draft.held", {"draft_id": str(draft), "reason": "unverified_sender"}, 0,
        at=datetime.now(UTC),
    )  # fmt: skip
    assert answer(await discard(env, lee, ticket, draft)) == discarded(draft)
    assert answer(await release(env, lee, ticket, draft)) == refused(
        "already_decided", status="discarded"
    )


# --- clocks: the decision is later than the hold it decides ---------------------------------------
@pytest.fixture
async def fixed(signing_keys: SigningKeys) -> AsyncIterator[tuple[Env, datetime]]:
    """An API whose clock stands still (as the fixed demo clock; here also its `wall_clock`)."""
    now = datetime.now(UTC).replace(microsecond=0)
    e = Env(signing_keys, clock=lambda: now)
    try:
        yield e, now
    finally:
        await e.close()


@pytest.mark.parametrize(
    "ahead", [timedelta(0), timedelta(minutes=5)], ids=["equal", "stepped_back"]
)
@pytest.mark.parametrize("decision", ["release", "discard"])
async def test_the_decision_is_later_than_its_hold_on_any_clock(
    fixed: tuple[Env, datetime], ahead: timedelta, decision: str
) -> None:
    env, now = fixed
    lee = await env.user(["specialist"])
    ticket, _, draft = await held_ticket(env)
    held_at = now + ahead
    await add_event(
        env, ticket, "draft.held", {"draft_id": str(draft), "reason": "autonomy_review"}, 0,
        at=held_at,
    )  # fmt: skip
    send = release if decision == "release" else discard
    assert (await send(env, lee, ticket, draft)).status_code == 200
    (row,) = await decisions(env, draft)
    assert row["at"] > held_at
    # `load_held` reads it as decided also when the status says `held`
    await env.owner_sql("UPDATE app.reply_drafts SET status = 'held' WHERE id = :d", d=draft)
    assert await shown_held(env, lee, ticket) is None


# --- the address ----------------------------------------------------------------------------------
async def test_the_rate_limit_counts_every_ticket_of_one_address(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, message, draft = await held_ticket(env)
    address = await address_of(env, message)
    rows = await replies_to(env, address.upper(), 1)
    rows += await replies_to(env, address, 2)
    assert answer(await release(env, lee, ticket, draft)) == refused(
        "not_releasable", reason="reply_rate_limited"
    )
    await assert_nothing_written(env, ticket, draft)
    await age_replies(env, rows[:1])
    assert answer(await release(env, lee, ticket, draft)) == released(draft)


# --- the console session --------------------------------------------------------------------------
@pytest.fixture
async def console(signing_keys: SigningKeys) -> AsyncIterator[ConsoleEnv]:
    e = ConsoleEnv(signing_keys)
    try:
        yield e
    finally:
        await e.close()


@pytest.mark.parametrize("decision", ["release", "discard"])
async def test_a_session_decides_with_its_access_token_and_only_from_the_console(
    console: ConsoleEnv, decision: str
) -> None:
    lee = await console.user(["specialist"])
    ticket, _, draft = await held_ticket(console)
    second, token = await console.another_pat(lee)
    response = await console.login(token)
    assert response.status_code == 200
    from fakes.m7b4_env import cookie_of

    sid, _ = cookie_of(response)
    url = path(ticket, draft, decision)
    for headers in (
        console_headers(origin=EVIL_ORIGIN, site="cross-site", console=None),
        console_headers(origin=EVIL_ORIGIN),
        console_headers(console=None),
    ):
        refused_ = await console.post(sid, url, json={}, headers=headers)
        assert answer(refused_) == (403, {"error": "origin_not_allowed"})
    await assert_nothing_written(console, ticket, draft)
    assert (await console.post(sid, url, json={})).status_code == 200
    (row,) = await decisions(console, draft)
    assert (row["user_id"], row["pat_id"]) == (lee.id, second)
