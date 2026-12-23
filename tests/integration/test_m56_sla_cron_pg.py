# ruff: noqa: PT018, F811
"""M5.6 T-SLA-1..3: the approval SLA cron (m5b-plan §7, §11.3) on committed rows of the dev
Postgres, the job run as `app_worker`, time injected (`fakes.m56_env`; the interfaces these tests
fix are listed in that module's docstring).

Owner decisions (quoted): mandate "no real money path, never unauthenticated"; ruling C "no token
in checkpoints or logs"; D-NOMODEL "no model call in M5b; templated reply only"; constitution
"the agent never acts on an escalated case"; C-3 "after a takeover the agent executes nothing".

Plan §7.2/§7.3 read here: remind at `remind_at` (50 %), reassign at `due_at` (100 %) to the pools
of the roles whose key is still missing, one templated holding reply per ticket decided at the
reassignment and sent through the outbound port.
"""

from __future__ import annotations

import contextlib
import importlib
import time
import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import text

from agent.outbound import RefusingOutboundMail
from fakes.contacts import fresh_address
from fakes.m56_env import (
    AMOUNT_MARK,
    DUE_AT,
    REMIND_AT,
    REQUESTED_AT,
    SO,
    TEN_MINUTES,
    Died,
    SlaOutbound,
    SlaWorld,
    sla,  # noqa: F401  (pytest fixture)
)

pytestmark = pytest.mark.integration


# --- T-SLA-1: reminder at 50 % -------------------------------------------------------------------
async def test_nothing_happens_before_half_the_sla(sla: SlaWorld) -> None:
    req = await sla.request()
    sla.at(REMIND_AT - timedelta(minutes=1))
    await sla.tick()
    assert await sla.untouched(req)


@pytest.mark.parametrize(
    "assigned", ["pool:supervisor", f"user:{uuid.uuid4()}"], ids=["pool:supervisor", "user"]
)
async def test_one_reminder_goes_to_the_assigned_approver_at_half_the_sla(
    sla: SlaWorld, assigned: str
) -> None:
    req = await sla.request(assigned_to=assigned)
    sla.at(REMIND_AT)
    await sla.tick()
    assert await sla.markers(req) == ["remind"]
    (note,) = await sla.notifications(req)
    assert (note["recipient"], note["kind"], note["ticket_id"]) == (
        assigned,
        "approval_reminder",
        req.ticket_id,
    )
    (event,) = await sla.events(req.ticket_id, "approval.reminder_sent")
    assert event["actor"] == "system"
    assert event["payload"] == {"approval_id": str(req.id), "assigned_to": assigned}
    row = await sla.request_row(req)
    assert (row["assigned_to"], row["status"]) == (assigned, "awaiting_approval")  # not moved
    assert sla.outbound.to(req.ticket_id) == []  # no holding reply at 50 %
    assert await sla.outbound_rows(req.ticket_id) == []


async def test_the_reminder_is_not_repeated_by_later_runs(sla: SlaWorld) -> None:
    req = await sla.request()
    for minutes in (0, 1, 30, 119):
        sla.at(REMIND_AT + timedelta(minutes=minutes))
        await sla.tick()
    assert await sla.markers(req) == ["remind"]
    assert len(await sla.notifications(req)) == 1
    assert len(await sla.events(req.ticket_id, "approval.reminder_sent")) == 1


# --- T-SLA-1: reassignment at 100 % --------------------------------------------------------------
async def test_the_request_is_reassigned_to_the_supervisor_pool_at_the_due_time(
    sla: SlaWorld,
) -> None:
    """06: requested 10:00 business time, 4 h SLA: reminder at 12:00, reassignment at 14:00."""
    assigned = f"user:{uuid.uuid4()}"
    req = await sla.request(assigned_to=assigned)
    sla.at(REMIND_AT)
    await sla.tick()
    assert (await sla.request_row(req))["assigned_to"] == assigned
    sla.at(DUE_AT - timedelta(seconds=1))
    await sla.tick()
    assert await sla.markers(req) == ["remind"]  # one second early: no reassignment
    sla.at(DUE_AT)
    await sla.tick()

    assert await sla.markers(req) == ["remind", "reassign"]
    row = await sla.request_row(req)
    assert (row["assigned_to"], row["status"]) == ("pool:supervisor", "awaiting_approval")
    got = [(n["recipient"], n["kind"]) for n in await sla.notifications(req)]
    assert sorted(got) == sorted(
        [(assigned, "approval_reminder"), ("pool:supervisor", "approval_reassigned")]
    )
    (event,) = await sla.events(req.ticket_id, "approval.reassigned")
    assert event["actor"] == "system"
    assert event["payload"] == {
        "approval_id": str(req.id),
        "from": assigned,
        "to": ["pool:supervisor"],
    }
    # the request is still decidable: nothing was decided, voided or closed by the cron
    assert (
        await sla.rows(
            "SELECT 1 FROM app.approval_request_closures WHERE approval_id = :i", i=req.id
        )
        == []
    )


async def test_a_first_run_after_the_due_time_does_both_steps_once(sla: SlaWorld) -> None:
    req = await sla.request()
    sla.at(DUE_AT + timedelta(hours=3))
    await sla.tick()
    await sla.tick()
    assert await sla.markers(req) == ["remind", "reassign"]
    assert len(await sla.events(req.ticket_id, "approval.reminder_sent")) == 1
    assert len(await sla.events(req.ticket_id, "approval.reassigned")) == 1


async def test_a_finance_only_request_goes_to_the_finance_pool(sla: SlaWorld) -> None:
    req = await sla.request(
        approvers=["finance"], tier="R3", sla_hours=8, assigned_to=f"user:{uuid.uuid4()}"
    )
    row = await sla.request_row(req)
    sla.at(row["due_at"] - timedelta(seconds=1))  # the R3 SLA is 8 business hours
    await sla.tick()
    assert await sla.markers(req) == ["remind"]
    sla.at(row["due_at"])
    await sla.tick()
    assert (await sla.request_row(req))["assigned_to"] == "pool:finance"  # not the supervisors
    reassigned = [n for n in await sla.notifications(req) if n["kind"] == "approval_reassigned"]
    assert [n["recipient"] for n in reassigned] == ["pool:finance"]
    (event,) = await sla.events(req.ticket_id, "approval.reassigned")
    assert event["payload"]["to"] == ["pool:finance"]


@pytest.mark.parametrize(
    ("given", "missing_pool"), [("finance", "pool:supervisor"), ("supervisor", "pool:finance")]
)
async def test_a_two_key_request_goes_to_the_pool_of_the_role_still_missing(
    sla: SlaWorld, given: str, missing_pool: str
) -> None:
    req = await sla.request(approvers=["finance", "supervisor"], tier="R3", sla_hours=4)
    await sla.give_key(req, given)
    sla.at(DUE_AT)
    await sla.tick()
    assert (await sla.request_row(req))["assigned_to"] == missing_pool
    reassigned = [n for n in await sla.notifications(req) if n["kind"] == "approval_reassigned"]
    assert [n["recipient"] for n in reassigned] == [missing_pool]
    (event,) = await sla.events(req.ticket_id, "approval.reassigned")
    assert event["payload"]["to"] == [missing_pool]


async def test_a_two_key_request_with_both_keys_missing_notifies_both_pools(
    sla: SlaWorld,
) -> None:
    req = await sla.request(approvers=["finance", "supervisor"], tier="R3", sla_hours=4)
    sla.at(DUE_AT)
    await sla.tick()
    row = await sla.request_row(req)
    assert row["assigned_to"] == "pool:finance"  # the first missing role, finance before supervisor
    got = sorted(
        n["recipient"] for n in await sla.notifications(req) if n["kind"] == "approval_reassigned"
    )
    assert got == ["pool:finance", "pool:supervisor"]
    (event,) = await sla.events(req.ticket_id, "approval.reassigned")
    assert event["payload"]["to"] == ["pool:finance", "pool:supervisor"]


# --- T-SLA-1: the holding reply -------------------------------------------------------------------
async def test_one_templated_holding_reply_goes_out_at_the_reassignment_not_before(
    sla: SlaWorld,
) -> None:
    req = await sla.request()
    sla.at(REMIND_AT)
    await sla.tick()
    assert sla.outbound.to(req.ticket_id) == []
    sla.at(DUE_AT)
    await sla.tick()
    await sla.tick()  # a second run at the same time and a later one add nothing
    sla.at(DUE_AT + timedelta(hours=30))
    await sla.tick()

    (email,) = sla.outbound.to(req.ticket_id)
    assert (
        email.to == sla.address
    )  # the verified sender address, not the From header's display name
    assert email.in_reply_to == req.rfc_id
    assert email.subject.strip() and email.body_text.strip()
    (row,) = await sla.outbound_rows(req.ticket_id)
    prompt = template()
    assert (row["kind"], row["status"], row["to_addr"]) == ("holding_reply", "sent", sla.address)
    assert row["template_version"] == prompt.version
    assert row["message_id"] == req.message_id
    assert row["sent_at"] == DUE_AT  # the injected clock, not the wall clock
    (event,) = await sla.events(req.ticket_id, "message.holding_reply_sent")
    assert event["actor"] == "system"
    assert event["payload"] == {
        "ticket_id": str(req.ticket_id),
        "outbound_id": str(row["id"]),
        "template_version": prompt.version,
    }


async def test_the_holding_reply_is_the_template_and_promises_nothing(sla: SlaWorld) -> None:
    req = await sla.request()
    sla.at(DUE_AT)
    await sla.tick()
    (email,) = sla.outbound.to(req.ticket_id)
    body = f"{email.subject}\n{email.body_text}"
    for forbidden in (AMOUNT_MARK, "98765", SO, "EUR", "USD", "\u20ac", "$", "{", "}"):
        assert forbidden not in body, forbidden
    for promise in ("refund", "credit note", "approved", "guarantee"):
        assert promise not in body.lower(), promise
    assert len(body) < 2000


def test_the_template_is_a_versioned_template_file() -> None:
    prompt = template()  # raises when the file or its version header is missing
    assert prompt.name == "holding_reply" and prompt.version.strip()
    assert prompt.text.strip()


async def test_a_ticket_gets_one_holding_reply_whatever_its_approvals(sla: SlaWorld) -> None:
    first = await sla.request()
    second = await sla.request(ticket_id=first.ticket_id, round_=1)
    sla.at(DUE_AT)
    await sla.ticks_together(2)
    await sla.tick()
    assert await sla.markers(first) == ["remind", "reassign"]
    assert await sla.markers(second) == ["remind", "reassign"]  # each request is still handled
    assert len(sla.outbound.to(first.ticket_id)) == 1
    assert len(await sla.outbound_rows(first.ticket_id)) == 1


async def test_a_refused_send_is_recorded_as_failed_and_never_retried(sla: SlaWorld) -> None:
    req = await sla.request()
    sla.at(DUE_AT)
    ctx = sla.ctx(outbound=RefusingOutboundMail())  # until M6.3 the port refuses
    await sla.tick(ctx=ctx)  # the cron survives the refusal
    assert await sla.markers(req) == ["remind", "reassign"]  # reassignment is not undone by it
    assert (await sla.request_row(req))["assigned_to"] == "pool:supervisor"
    (row,) = await sla.outbound_rows(req.ticket_id)
    assert row["status"] == "failed" and row["sent_at"] is None
    (event,) = await sla.events(req.ticket_id, "message.holding_reply_failed")
    assert event["actor"] == "system"
    await sla.tick()  # a later run with a working port does not try again
    assert sla.outbound.to(req.ticket_id) == []
    assert [r["status"] for r in await sla.outbound_rows(req.ticket_id)] == ["failed"]


# --- T-SLA-1: exactly once across overlapping runs ----------------------------------------------
@pytest.mark.parametrize("runs", [2, 5])
async def test_overlapping_cron_runs_make_one_reminder_one_reassignment_one_reply(
    sla: SlaWorld, runs: int
) -> None:
    req = await sla.request(assigned_to=f"user:{uuid.uuid4()}")
    sla.at(DUE_AT)
    await sla.ticks_together(runs)
    assert await sla.markers(req) == ["remind", "reassign"]
    assert len(await sla.notifications(req, "approval_reminder")) == 1
    assert len(await sla.notifications(req, "approval_reassigned")) == 1
    assert len(await sla.events(req.ticket_id, "approval.reminder_sent")) == 1
    assert len(await sla.events(req.ticket_id, "approval.reassigned")) == 1
    assert len(sla.outbound.to(req.ticket_id)) == 1
    assert [r["status"] for r in await sla.outbound_rows(req.ticket_id)] == ["sent"]
    assert len(await sla.events(req.ticket_id, "message.holding_reply_sent")) == 1


async def test_overlapping_runs_at_half_the_sla_make_one_reminder(sla: SlaWorld) -> None:
    req = await sla.request()
    sla.at(REMIND_AT)
    await sla.ticks_together(4)
    assert await sla.markers(req) == ["remind"]
    assert len(await sla.notifications(req)) == 1
    assert len(await sla.events(req.ticket_id, "approval.reminder_sent")) == 1


async def test_a_failure_between_the_effect_and_its_marker_loses_and_doubles_nothing(
    sla: SlaWorld,
) -> None:
    """The reminder's notification, event and marker are one transaction: a database error while
    the event is written (here a trigger, dropped afterwards) leaves no marker and no effect, and
    the next run does the step once."""
    req = await sla.request()
    name = f"m56_fail_{uuid.uuid4().hex[:8]}"
    async with sla.owner.begin() as c:
        await c.execute(
            text(
                f"CREATE FUNCTION app.{name}() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN"
                f" IF NEW.type = 'approval.reminder_sent' AND NEW.ticket_id = '{req.ticket_id}'"
                " THEN RAISE EXCEPTION 'm56 simulated failure'; END IF; RETURN NEW; END $$"
            )
        )
        await c.execute(
            text(
                f"CREATE TRIGGER {name} BEFORE INSERT ON app.ticket_events"
                f" FOR EACH ROW EXECUTE FUNCTION app.{name}()"
            )
        )
    try:
        sla.at(REMIND_AT)
        with contextlib.suppress(Exception):  # one request's failure may or may not reach us
            await sla.tick()
        assert await sla.markers(req) == []
        assert await sla.notifications(req) == []
        assert await sla.events(req.ticket_id, "approval.reminder_sent") == []
    finally:
        async with sla.owner.begin() as c:
            await c.execute(text(f"DROP TRIGGER {name} ON app.ticket_events"))
            await c.execute(text(f"DROP FUNCTION app.{name}()"))
    await sla.tick()
    await sla.tick()
    assert await sla.markers(req) == ["remind"]
    assert len(await sla.notifications(req)) == 1
    assert len(await sla.events(req.ticket_id, "approval.reminder_sent")) == 1


async def test_the_job_uses_the_injected_clock_and_never_waits(sla: SlaWorld) -> None:
    req = await sla.request()
    sla.at(REQUESTED_AT - timedelta(days=400))  # a clock far from the wall clock
    started = time.monotonic()
    await sla.tick()
    assert await sla.untouched(req)
    sla.at(DUE_AT)
    await sla.tick()
    assert time.monotonic() - started < 10  # no real sleeps
    assert await sla.markers(req) == ["remind", "reassign"]


# --- T-SLA-1: requests the cron leaves alone ----------------------------------------------------
@pytest.mark.parametrize("status", ["approved", "rejected", "taken_over"])
async def test_a_decided_request_is_skipped(sla: SlaWorld, status: str) -> None:
    req = await sla.request()
    await sla.set_status(req, status)
    sla.at(DUE_AT + timedelta(hours=1))
    await sla.tick()
    assert await sla.untouched(req)


@pytest.mark.parametrize(
    ("closure", "reason"),
    [
        ("voided", "ticket_not_actionable"),
        ("expired", "token_expired"),
        ("consumed", "all_actions_executed"),
    ],
)
async def test_a_closed_request_is_skipped(sla: SlaWorld, closure: str, reason: str) -> None:
    req = await sla.request()
    await sla.set_status(req, "approved")
    await sla.close_request(req, closure, reason)
    sla.at(DUE_AT + timedelta(hours=1))
    await sla.tick()
    assert await sla.untouched(req)


async def test_a_request_decided_after_the_reminder_is_not_reassigned(sla: SlaWorld) -> None:
    req = await sla.request()
    sla.at(REMIND_AT)
    await sla.tick()
    await sla.set_status(req, "rejected")
    sla.at(DUE_AT)
    await sla.tick()
    assert await sla.markers(req) == ["remind"]
    assert await sla.events(req.ticket_id, "approval.reassigned") == []
    assert sla.outbound.to(req.ticket_id) == []


@pytest.mark.parametrize(
    "ticket",
    [
        {"status": "escalated"},
        {"assignee": "taken-over-by-a-human"},
        {"flags": ["sanctions_hit"]},
        {"flags": ["bec_suspected"]},
        {"flags": ["escalation_signal"]},
    ],
    ids=["escalated", "taken_over", "sanctions_hit", "bec_suspected", "escalation_signal"],
)
async def test_no_reminder_and_no_holding_reply_on_a_ticket_the_agent_must_not_act_on(
    sla: SlaWorld, ticket: dict[str, Any]
) -> None:
    """FR-ESC-02 / C-3: the request stays awaiting_approval and visible; the cron neither
    reminds (plan §7.2: agent-actionable only) nor writes to the buyer (§7.3)."""
    req = await sla.request(**ticket)
    sla.at(REMIND_AT)
    await sla.tick()
    assert await sla.markers(req) == []
    assert await sla.notifications(req) == []
    sla.at(DUE_AT + timedelta(hours=2))
    await sla.tick()
    assert sla.outbound.to(req.ticket_id) == []
    assert await sla.outbound_rows(req.ticket_id) == []
    assert await sla.events(req.ticket_id, "message.holding_reply") == []
    assert (await sla.request_row(req))["status"] == "awaiting_approval"


# --- T-SLA-2: holding-reply eligibility ---------------------------------------------------------
INELIGIBLE: list[tuple[str, dict[str, Any]]] = [
    ("escalated", {"status": "escalated"}),
    ("taken_over", {"assignee": "human-took-it"}),
    ("closed", {"status": "closed"}),
    ("sanctions_hit", {"flags": ["sanctions_hit"]}),
    ("bec_suspected", {"flags": ["bec_suspected"]}),
    ("unverified_sender", {"verified": False}),
    ("outsider_only", {"verified": False, "ticket_buyer": None}),
    ("automatic_mail", {"auto": True}),
    ("another_buyers_message", {"buyer": "B-99999"}),
]


@pytest.mark.parametrize(("case", "kw"), INELIGIBLE, ids=[c for c, _ in INELIGIBLE])
async def test_the_buyer_gets_no_holding_reply_when_the_ticket_is_not_eligible(
    sla: SlaWorld, case: str, kw: dict[str, Any]
) -> None:
    req = await sla.request(**kw)
    sla.at(DUE_AT + timedelta(hours=1))
    await sla.ticks_together(2)
    assert sla.outbound.to(req.ticket_id) == [], case
    assert await sla.outbound_rows(req.ticket_id) == [], case
    assert await sla.events(req.ticket_id, "message.holding_reply") == [], case


async def test_the_holding_reply_goes_to_the_verified_address_of_the_message(
    sla: SlaWorld,
) -> None:
    # each test's own addresses (owner rule 2026-12-21): the reply rate limit counts committed rows
    # per recipient, a shared address would carry another run's holding reply
    mine, theirs = fresh_address(), fresh_address()
    req = await sla.request(address=mine)
    other = await sla.request(address=theirs)
    sla.at(DUE_AT)
    await sla.tick()
    assert [e.to for e in sla.outbound.to(req.ticket_id)] == [mine]
    assert [e.to for e in sla.outbound.to(other.ticket_id)] == [theirs]


# --- T-SLA-3: claim, then send ------------------------------------------------------------------
async def test_a_crash_after_the_claim_and_before_the_send_never_sends_later(
    sla: SlaWorld,
) -> None:
    req = await sla.request()
    sla.at(DUE_AT)
    sla.outbound.die_before = True
    with pytest.raises(Died):
        await sla.tick()
    (row,) = await sla.outbound_rows(req.ticket_id)
    assert row["status"] == "sending" and row["claimed_at"] == DUE_AT
    assert sla.outbound.to(req.ticket_id) == []
    sla.outbound.die_before = False

    sla.advance(TEN_MINUTES - timedelta(seconds=1))  # not yet "left in sending for 10 minutes"
    await sla.tick()
    assert sla.outbound.to(req.ticket_id) == []
    assert "holding_reply_uncertain" not in (await sla.ticket_row(req.ticket_id))["flags"]

    sla.advance(timedelta(minutes=2))
    await sla.tick()
    await sla.tick()
    assert sla.outbound.to(req.ticket_id) == []  # never sent again: it may have gone out
    assert (await sla.outbound_rows(req.ticket_id))[0]["status"] == "sending"
    assert "holding_reply_uncertain" in (await sla.ticket_row(req.ticket_id))["flags"]
    (event,) = await sla.events(req.ticket_id, "message.holding_reply_uncertain")
    assert event["actor"] == "system"
    assert await sla.markers(req) == ["remind", "reassign"]


async def test_a_crash_after_the_send_never_sends_a_second_time(sla: SlaWorld) -> None:
    req = await sla.request()
    sla.at(DUE_AT)
    sla.outbound.die_after = True
    with pytest.raises(Died):
        await sla.tick()
    assert len(sla.outbound.to(req.ticket_id)) == 1
    sla.outbound.die_after = False
    for minutes in (1, 11, 60):
        sla.at(DUE_AT + timedelta(minutes=minutes))
        await sla.tick()
    assert len(sla.outbound.to(req.ticket_id)) == 1
    assert len(await sla.outbound_rows(req.ticket_id)) == 1
    assert "holding_reply_uncertain" in (await sla.ticket_row(req.ticket_id))["flags"]


async def test_two_runs_cannot_both_claim_the_send(sla: SlaWorld) -> None:
    req = await sla.request()
    sla.at(DUE_AT)
    other = SlaOutbound()
    await sla.tick()
    await sla.tick(ctx=sla.ctx(outbound=other))
    assert len(sla.outbound.to(req.ticket_id)) + len(other.to(req.ticket_id)) == 1


# --- the worker role: only what the cron needs --------------------------------------------------
async def test_the_cron_runs_as_the_worker_role_and_gives_no_approval_key_and_no_token(
    sla: SlaWorld,
) -> None:
    """Mandate: never unauthenticated, no real money path. The job's session factory is the
    worker role's; after a full run no decision, token or closure exists for the request."""
    req = await sla.request()
    sla.at(DUE_AT)
    async with sla.ctx()["session_factory"]() as s:
        assert (await s.execute(text("SELECT current_user"))).scalar_one() == "app_worker"
        await s.rollback()
    await sla.tick()
    for table in ("approval_decisions", "approval_tokens", "approval_request_closures"):
        got = await sla.rows(f"SELECT 1 FROM app.{table} WHERE approval_id = :i", i=req.id)  # noqa: S608
        assert got == [], table
    assert (await sla.request_row(req))["status"] == "awaiting_approval"
    assert (await sla.ticket_row(req.ticket_id))["assignee_id"] is None  # nobody was assigned


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("has_table_privilege('app_worker', 'app.approval_sla_actions', 'INSERT')", True),
        ("has_table_privilege('app_worker', 'app.notifications', 'INSERT')", True),
        ("has_table_privilege('app_worker', 'app.outbound_messages', 'INSERT')", True),
        ("has_column_privilege('app_worker', 'app.outbound_messages', 'status', 'UPDATE')", True),
        (
            "has_column_privilege('app_worker', 'app.outbound_messages', 'claimed_at', 'UPDATE')",
            True,
        ),
        (
            "has_column_privilege('app_worker', 'app.approval_requests', 'assigned_to', 'UPDATE')",
            True,
        ),
        ("has_column_privilege('app_worker', 'app.tickets', 'flags', 'UPDATE')", True),
        ("has_table_privilege('app_worker', 'app.ticket_events', 'INSERT')", True),
        ("has_table_privilege('app_worker', 'app.approval_decisions', 'INSERT')", False),
        ("has_table_privilege('app_worker', 'app.approval_tokens', 'SELECT')", False),
        ("has_table_privilege('app_worker', 'app.personal_access_tokens', 'SELECT')", False),
        ("has_column_privilege('app_worker', 'app.approval_requests', 'status', 'UPDATE')", False),
        ("has_column_privilege('app_worker', 'app.tickets', 'assignee_id', 'UPDATE')", False),
        ("has_table_privilege('app_worker', 'app.approval_sla_actions', 'UPDATE')", False),
        ("has_table_privilege('app_worker', 'app.approval_sla_actions', 'DELETE')", False),
    ],
)
async def test_the_worker_role_has_what_the_cron_needs_and_no_more(
    sla: SlaWorld, sql: str, expected: bool
) -> None:
    (row,) = await sla.rows(f"SELECT {sql} AS ok")
    assert row["ok"] is expected, sql


# --- the cron is off unless enabled (the running worker must not act on test rows) -------------
async def test_a_disabled_cron_leaves_a_due_request_alone(sla: SlaWorld) -> None:
    """Hazard: the worker container runs the registered cron on the wall clock against the dev
    database. `on_startup` copies the setting APPROVAL_SLA_CRON_ENABLED into
    `ctx["approval_sla_enabled"]`; a False there makes the tick return before it touches the
    database. A context WITHOUT the key is disabled too (the gate fails closed; the test
    contexts set the key True explicitly)."""
    req = await sla.request()
    sla.at(DUE_AT + timedelta(hours=1))
    off = {**sla.ctx(), "approval_sla_enabled": False}
    await sla.tick(ctx=off)
    assert await sla.untouched(req)
    main = importlib.import_module("worker.main")
    (job,) = [j for j in main.WorkerSettings.cron_jobs if j.name == "approval_sla"]
    await job.coroutine(off)  # the registered entry point, as arq calls it
    assert await sla.untouched(req)
    keyless = {k: v for k, v in sla.ctx().items() if k != "approval_sla_enabled"}
    await sla.tick(ctx=keyless)
    await job.coroutine(keyless)
    assert await sla.untouched(req)
    await sla.tick(ctx={**sla.ctx(), "approval_sla_enabled": True})
    assert await sla.markers(req) == ["remind", "reassign"]


def template() -> Any:
    """The holding-reply template (loaded late: its module is part of M5.6)."""
    return importlib.import_module("agent.templates").load_template("holding_reply")
