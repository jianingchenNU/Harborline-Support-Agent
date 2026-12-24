# ruff: noqa: PT018
"""Steps about a person who answers a ticket the agent declined to answer, shared by the scenarios
of 15_console_replies.feature and 16_model_check_and_drafts.feature. A module takes them with
`from fakes.reply_steps import *` (and those of `fakes.console_steps`)."""

from __future__ import annotations

import dataclasses
import importlib
import uuid
from pathlib import Path
from typing import Any

import httpx
from pytest_bdd import given, parsers, then

from agent.normalize.enrich import Translation
from fakes.console_steps import Console, sign_in
from fakes.fake_chat_model import FakeResponse
from fakes.m7b6_env import ReleaseWorker, query
from fakes.m54b_env import SigningKeys
from fakes.m54c_env import World
from fakes.m61_env import ScriptedReranker, kb_deps
from fakes.sop_env import SopScriptModel, classification_for

QUESTION = "Hello,\n\nDo you ship to Antarctica research stations by drone?\n"


class _Translating(SopScriptModel):
    """The run's model; the translation of a mail that is not in English is `QUESTION`."""

    async def _agenerate(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
        if self.structured_schemas and self.structured_schemas[-1] is Translation:
            self.structured_schemas.clear()
            self.responses, self.cursor = [FakeResponse(structured={"text_en": QUESTION})], 0
            return self._generate(messages)
        return await super()._agenerate(messages, *args, **kwargs)


def get(run: Any, console: Console, name: str, url: str) -> httpx.Response:
    response: httpx.Response = run(console.env.get(console.sids[name], url))
    assert response.status_code == 200, response.text
    return response


def post(run: Any, console: Console, name: str, url: str, body: Any) -> httpx.Response:
    console.last = name
    response: httpx.Response = run(console.env.post(console.sids[name], url, json=body))
    console.response = response
    return response


def run_queued_jobs(run: Any, console: Console) -> None:
    """The queue: one `release_reply` for every job the API asked for, each once."""
    worker = ReleaseWorker(console.env, outbound=console.port)
    console.port = worker.outbound
    for draft in console.env.enqueuer.releases:
        run(worker.run(draft))
    console.env.enqueuer.releases.clear()


def drafts(run: Any, console: Console) -> list[dict[str, Any]]:
    sql = "SELECT * FROM app.reply_drafts WHERE ticket_id = :t ORDER BY version, created_at"
    return run(query(console.env, sql, t=console.ticket))


async def declined(
    console: Console, tmp_path: Path, signing_keys: SigningKeys, body: str = QUESTION
) -> None:
    """A question for which the agent finds nothing in the knowledge base: it writes no reply."""
    world = await World.open(tmp_path, signing_keys, api=console.env, autonomy_for=lambda _i: "L1")
    console.world = world
    console.ids = await world.durable.deliver_mail(body=body)
    console.ticket = uuid.UUID(console.ids["ticket_id"])
    world.tickets.append(console.ticket)
    world.messages.append(uuid.UUID(console.ids["message_id"]))
    model = _Translating(
        responses=[], classification=classification_for("customs_duties_inquiry"), script=[]
    )
    worker = await world.worker("W1", model=model)
    deps = dataclasses.replace(worker.deps, **kb_deps(ScriptedReranker({"": 0.0})))
    build: Any = importlib.import_module("agent.pipeline").build_pipeline
    worker.ctx["pipeline"] = build(deps, checkpointer=worker.saver)
    assert await worker.inbound(console.ids["message_id"]) == "processed"
    (row,) = await query(
        console.env,
        "SELECT status, status_reason FROM app.tickets WHERE id = :t",
        t=console.ticket,
    )
    assert (row["status"], row["status_reason"]) == ("human_review", "no_grounding")
    console.port = deps.outbound
    console.deps = deps


def taken_by(
    run: Any,
    console: Console,
    tmp_path: Path,
    signing_keys: SigningKeys,
    name: str,
    body: str = QUESTION,
) -> None:
    run(declined(console, tmp_path, signing_keys, body))
    assert drafts(run, console) == [] and console.port.sent == []
    sign_in(run, console, name)  # the scenario says nothing about the sign-in
    response = post(run, console, name, f"/v1/tickets/{console.ticket}/takeover", None)
    assert response.status_code == 200, response.text


@given(parsers.parse('a ticket the agent declined to answer and that "{name}" has taken'))
@given(parsers.parse('a ticket that "{name}" has taken'))
def _taken(
    run: Any, console: Console, tmp_path: Path, signing_keys: SigningKeys, name: str
) -> None:
    taken_by(run, console, tmp_path, signing_keys, name)


@then("no email is sent")
def _no_mail(run: Any, console: Console) -> None:
    """Also when a job runs for the drafts of the ticket although the API queued none."""
    assert console.env.enqueuer.release_attempts == []
    worker = ReleaseWorker(console.env, outbound=console.port)
    console.port = worker.outbound
    for draft in drafts(run, console):
        run(worker.run(draft["id"]))
    assert console.port.sent == []
    sql = "SELECT id FROM app.outbound_messages WHERE ticket_id = :t"
    assert run(query(console.env, sql, t=console.ticket)) == []
