# ruff: noqa: PT018
"""`get_known_contact_domains` returns a customer list. Owner note (2026-12-20, verbatim): "It is
used for comparison only: never in a model context, a log line, an event or a case file. The flag
and the case file carry only the matched known domain and the sender's domain. A test for each
sink."

Arrangement: several known contact domains are seeded; a look-alike sender (nordhavn-interiors.
example, matched against nordhavn.example) writes. Every other known domain is a canary that must
appear in no sink: no model request, no captured structlog line, no `app.events` payload, no
case-file payload, no ticket flag or ticket row. The flag, the event and the case file carry
exactly the matched domain and the sender's domain.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
import structlog

from fakes import m55_env as m55
from fakes.contacts import ANNA, DEFAULT_CONTACTS, FakeContactLookup
from fakes.intake_env import IntakeEnv
from fakes.m62a_env import model_requests, send, text_of

pytestmark = pytest.mark.integration
LOOKALIKE = "anna.berg@nordhavn-interiors.example"
LOOKALIKE_AUTH = (
    "mx.harborline.example; spf=pass smtp.mailfrom=nordhavn-interiors.example;"
    " dkim=pass header.d=nordhavn-interiors.example",
)
MATCHED, SENDER_DOMAIN = "nordhavn.example", "nordhavn-interiors.example"
CANARIES = ("zebrafjord.example", "quillmarsh.example", "tidewrack.example", "kystbo.example")


def contacts() -> FakeContactLookup:
    seeded = dict(DEFAULT_CONTACTS)
    seeded["a.one@zebrafjord.example"] = ("C-90001-1", "B-90001", True)
    seeded["b.two@quillmarsh.example"] = ("C-90002-1", "B-90002", True)
    seeded["c.three@tidewrack.example"] = ("C-90003-1", "B-90003", True)
    return FakeContactLookup(seeded)


async def lookalike_run(intake: IntakeEnv) -> tuple[dict[str, Any], Any, list[dict[str, Any]]]:
    with structlog.testing.capture_logs() as logs:
        ids, result = await send(
            intake,
            "sink-1",
            "Please redirect shipment SO-2026-01842 to a new address.",
            intent="order_modification",
            sender=LOOKALIKE,
            auth=LOOKALIKE_AUTH,
            contacts=contacts(),
        )
    return ids, result, logs


def unmatched(blob: str) -> list[str]:
    return [d for d in CANARIES if d in blob]


async def test_the_arrangement_flags_the_lookalike_against_the_matched_domain(
    intake: IntakeEnv,
) -> None:
    ids, _, _ = await lookalike_run(intake)
    ticket = await intake.ticket(ids["ticket_id"])
    assert "lookalike_domain" in ticket.flags
    events = [
        e for e in await intake.events_of(ids["ticket_id"]) if e.type == "ticket.lookalike_domain"
    ]
    assert len(events) == 1
    assert events[0].payload["against"] == MATCHED


async def test_sink_model_requests_never_hold_a_known_domain_but_the_senders(
    intake: IntakeEnv,
) -> None:
    await lookalike_run(intake)
    blob = "\n".join(text_of(r) for r in model_requests(intake))
    assert unmatched(blob) == []
    assert "nordhavn.example" not in blob.replace(SENDER_DOMAIN, "")  # not even the matched one


async def test_sink_log_lines_never_hold_an_unmatched_known_domain(intake: IntakeEnv) -> None:
    _, _, logs = await lookalike_run(intake)
    blob = json.dumps(logs, default=str)
    assert unmatched(blob) == []
    # a log line may name the matched domain and the sender's, nothing else of the list
    assert "known_domains" not in blob and "domains=" not in blob


async def test_sink_events_never_hold_an_unmatched_known_domain(intake: IntakeEnv) -> None:
    ids, _, _ = await lookalike_run(intake)
    rows = await m55.rows(intake, "SELECT type, payload FROM app.ticket_events")
    blob = json.dumps([[r["type"], r["payload"]] for r in rows], default=str)
    assert unmatched(blob) == []
    mine = [
        e for e in await intake.events_of(ids["ticket_id"]) if e.type == "ticket.lookalike_domain"
    ]
    assert set(mine[0].payload) == {"message_id", "rule", "against"}
    assert mine[0].payload["against"] == MATCHED


async def test_sink_case_file_carries_only_the_matched_and_the_senders_domain(
    intake: IntakeEnv,
) -> None:
    ids, _, _ = await lookalike_run(intake)
    files = await m55.case_files(intake, ids["ticket_id"])
    blob = json.dumps([[f["reasons"], f["payload"]] for f in files], default=str)
    assert unmatched(blob) == []
    if files:  # a look-alike case file, when one is written, names exactly the two domains
        for needle in (MATCHED, SENDER_DOMAIN):
            assert needle in blob
        domains = {w for w in blob.replace('"', " ").split() if w.endswith(".example")}
        assert domains <= {MATCHED, SENDER_DOMAIN, f"{ANNA.split('@')[1]}"} | {SENDER_DOMAIN}


async def test_sink_ticket_row_and_flags_hold_no_list(intake: IntakeEnv) -> None:
    ids, _, _ = await lookalike_run(intake)
    ticket = await intake.ticket(ids["ticket_id"])
    blob = json.dumps(
        {"flags": ticket.flags, "reason": ticket.status_reason, "status": ticket.status},
        default=str,
    )
    assert unmatched(blob) == []
    assert all("." not in f for f in ticket.flags)  # a flag is a name, never a domain
