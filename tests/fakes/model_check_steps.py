"""Steps of the scenarios about the model check (M8.0) in 16_model_check_and_drafts.feature, for
`from fakes.model_check_steps import *` next to `fakes.console_steps` and `fakes.reply_steps`. The
agent's reply is written and judged by the real graph, a person's text by the real API; the models
are fakes, and `parse_guard` reads what the check was asked."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from pytest_bdd import given, parsers, then, when

from fakes.console_steps import Console
from fakes.m7b6_env import ticket_of
from fakes.m54b_env import SigningKeys
from fakes.m54c_env import World
from fakes.m61_env import draft_payload, draft_requests, paragraph, script_drafts
from fakes.m62b_env import (
    checks_of,
    drafter_finding_tags,
    guard_requests,
    hold,
    parse_guard,
    reset_guard,
    script_guard,
)
from fakes.m63_env import order_status_mail
from fakes.reply_steps import drafts, post, run_queued_jobs
from fakes.sop_env import SopScriptModel

NO_FACT = "No fact of the ticket says this."


@dataclass
class Judged:
    reply: str = ""  # what the agent writes
    worker: Any = None
    model: Any = None
    check: dict[str, Any] | None = None  # the answer a person got for a text


@pytest.fixture
def judged() -> Iterator[Judged]:
    reset_guard()
    yield Judged()
    reset_guard()


@given(parsers.parse('the agent writes the reply "{text}"'))
def _agent_writes(
    run: Any, console: Console, tmp_path: Path, signing_keys: SigningKeys, judged: Judged, text: str
) -> None:
    async def arrange() -> None:
        world = await World.open(
            tmp_path, signing_keys, api=console.env, autonomy_for=lambda _i: "L1"
        )
        console.world = world
        console.ids, judged.worker = await order_status_mail(world)

    run(arrange())
    console.ticket = uuid.UUID(console.ids["ticket_id"])
    console.port = judged.worker.deps.outbound
    judged.reply = text
    judged.model = judged.worker.deps.models.get("reasoning")
    script_drafts(judged.model, lambda c: draft_payload([paragraph(s, text) for s in c.subtasks]))


@given("the model check finds no fact for that statement")
def _no_fact_for_that(judged: Judged) -> None:
    script_guard(hold(claim=judged.reply, detail=NO_FACT))


@given(parsers.parse('the model check finds no fact for "{text}"'))
def _no_fact_for(console: Console, judged: Judged, text: str) -> None:
    judged.model = console.env.check_model = SopScriptModel(responses=[])
    script_guard(hold(claim=text, detail=NO_FACT))


@when("the reply is checked")
def _reply_is_checked(run: Any, console: Console, judged: Judged) -> None:
    assert run(judged.worker.inbound(console.ids["message_id"])) == "processed"


@then("the agent writes the reply again once")
def _again_once(run: Any, console: Console, judged: Judged) -> None:
    first, second = draft_requests(judged.model)
    assert drafter_finding_tags(str(first[-1].content)) == []
    assert drafter_finding_tags(str(second[-1].content)) == ["unsupported_claim"]
    versions = drafts(run, console)
    assert [checks_of(d) for d in versions] == [{"unsupported_claim"}] * 2  # nothing by code
    asked = guard_requests(judged.worker.deps.models.get("fast"))
    assert [list(parse_guard(m).paragraphs.values()) for m in asked] == [[judged.reply]] * 2


@then(
    parsers.parse(
        'after a second unsupported reply the ticket is in review with the reason "{reason}"'
    )
)
def _in_review(run: Any, console: Console, reason: str) -> None:
    ticket = run(ticket_of(console.env, console.ticket))
    assert (ticket["status"], ticket["status_reason"]) == ("human_review", reason)
    assert [d["status"] for d in drafts(run, console)] == ["superseded", "held"]


@when(parsers.parse('"{name}" checks and sends the reply "{text}"'))
def _checks_and_sends(run: Any, console: Console, judged: Judged, name: str, text: str) -> None:
    url = f"/v1/tickets/{console.ticket}"
    checked = post(run, console, name, f"{url}/reply-check", {"reply_text": text})
    assert checked.status_code == 200, checked.text
    judged.check = checked.json()
    (asked,) = guard_requests(judged.model)
    assert list(parse_guard(asked).paragraphs.values()) == [text]
    body = {
        "reply_id": str(uuid.uuid4()),
        "message_id": console.ids["message_id"],
        "reply_text": text,
    }
    sent = post(run, console, name, f"{url}/replies", body)
    assert sent.status_code == 200, sent.text
    run_queued_jobs(run, console)


@then(parsers.parse('"{name}" is shown the advice of the model'))
def _shown_the_advice(console: Console, judged: Judged, name: str) -> None:
    assert console.last == name
    assert judged.check is not None
    assert judged.check["model_check"] == "checked"
    (advice,) = judged.check["model_findings"]
    assert advice["check"] == "unsupported_claim"
    assert NO_FACT in advice["detail"]
