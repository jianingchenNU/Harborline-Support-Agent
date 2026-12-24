"""Steps of the scenarios about "Draft with AI" (M8.0b) in 16_model_check_and_drafts.feature, for
`from fakes.draft_request_steps import *` next to `fakes.console_steps` and `fakes.reply_steps`.

The ticket is made by the real graph, the person acts through the API with their session, and the
job the API queued runs with the worker's deps and a fake model. The reply field is the page's:
here `Field` does what `src/components/tickets/draft-request.tsx` of the console does with the
answer of the API; that component is tested in `apps/console/tests/tickets/draft-request.test.tsx`.
"""

from __future__ import annotations

import dataclasses
import importlib
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from pytest_bdd import given, parsers, then, when

from agent.drafting.language import detect
from agent.llm.router import StaticModelRouter
from fakes.console_steps import Console
from fakes.fake_chat_model import FakeResponse
from fakes.m7b6_env import ticket_of
from fakes.m54b_env import SigningKeys
from fakes.m61_env import (
    DraftContext,
    ScriptedReranker,
    draft_payload,
    draft_requests,
    human_text,
    kb_deps,
    paragraph,
    script_drafts,
)
from fakes.reply_steps import get, post, run_queued_jobs, taken_by
from fakes.sop_env import SopScriptModel

DRAFT_PAGE = Path(__file__).parents[2] / "apps/console/src/components/tickets/draft-request.tsx"
GERMAN_MAIL = "Guten Tag,\n\nliefern Sie per Drohne an Forschungsstationen in der Antarktis?\n"
ENGLISH = "Thank you for your message. We are happy to help you with your Harborline orders."
GERMAN = "Vielen Dank für Ihre Nachricht. Wir verkaufen nur Haushaltswaren und helfen Ihnen gern."


@dataclass
class Field:
    """The reply field of the page and the draft it began with."""

    text: str = ""
    suggestion: str | None = None
    answer: dict[str, Any] | None = None
    model: Any = None
    silent: bool = False


@pytest.fixture
def field() -> Field:
    return Field()


def _write(context: DraftContext) -> dict[str, Any]:
    text = GERMAN if context.language == "de" else ENGLISH
    return draft_payload([paragraph(context.subtasks[0], text)], language=context.language or "en")


def _asks(run: Any, console: Console, field: Field, name: str, instruction: str = "") -> None:
    url = f"/v1/tickets/{console.ticket}/draft-requests"
    response = post(run, console, name, url, {"instruction": instruction})
    assert response.status_code == 200, response.text
    field.model = SopScriptModel(responses=[])
    script_drafts(field.model, FakeResponse(error="unavailable") if field.silent else _write)
    deps = dataclasses.replace(
        console.deps,
        models=StaticModelRouter({"fast": field.model, "reasoning": field.model}),
        **kb_deps(ScriptedReranker({"": 0.0})),
    )
    job: Any = importlib.import_module("worker.main").write_draft_suggestion
    (request,) = console.env.enqueuer.suggestions
    console.env.enqueuer.suggestions.clear()
    run(job({"deps": deps}, str(request)))
    answer: dict[str, Any] = get(run, console, name, f"{url}/{request}").json()
    field.answer = answer
    if answer["status"] == "ready" and not field.text:
        field.text, field.suggestion = answer["body_text"], answer["id"]


@given(parsers.parse('a ticket with a German mail that "{name}" has taken'))
def _german(
    run: Any, console: Console, tmp_path: Path, signing_keys: SigningKeys, name: str
) -> None:
    taken_by(run, console, tmp_path, signing_keys, name, GERMAN_MAIL)


@given(parsers.parse('"{name}" has written "{text}" in the reply field'))
def _has_written(field: Field, name: str, text: str) -> None:
    del name
    field.text = text


@given("the model gives no answer")
def _silent(field: Field) -> None:
    field.silent = True


@when(parsers.parse('"{name}" asks for a draft'))
def _asks_for_a_draft(run: Any, console: Console, field: Field, name: str) -> None:
    _asks(run, console, field, name)


@when(parsers.parse('"{name}" asks for a draft with the instruction "{text}"'))
def _asks_with(run: Any, console: Console, field: Field, name: str, text: str) -> None:
    _asks(run, console, field, name, text)
    (request,) = draft_requests(field.model)
    assert text in human_text(request)


def _own_reply(console: Console, field: Field, text: str) -> dict[str, Any]:
    assert field.answer is not None
    return {
        "reply_id": str(uuid.uuid4()),
        "message_id": console.ids["message_id"],
        "reply_text": text,
        "suggestion_id": field.suggestion,
    }


@when(parsers.parse('"{name}" asks for a draft, changes it and sends it'))
def _changes_and_sends(run: Any, console: Console, field: Field, name: str) -> None:
    _asks(run, console, field, name)
    body = _own_reply(console, field, f"{field.text}\n\nBest regards, Lee")
    response = post(run, console, name, f"/v1/tickets/{console.ticket}/replies", body)
    assert response.status_code == 200, response.text
    run_queued_jobs(run, console)


@when(parsers.parse('"{name}" tries to send the reply "{text}"'))
def _tries_to_send(run: Any, console: Console, field: Field, name: str, text: str) -> None:
    body = _own_reply(console, field, text)
    post(run, console, name, f"/v1/tickets/{console.ticket}/replies", body)


@when(parsers.parse('"{name}" tries to ask for a draft on it'))
def _tries_to_ask(run: Any, console: Console, name: str) -> None:
    post(run, console, name, f"/v1/tickets/{console.ticket}/draft-requests", {})


@then("the draft is in the reply field")
def _draft_in_field(field: Field) -> None:
    assert field.answer is not None
    assert field.answer["status"] == "ready"
    assert field.text == field.answer["body_text"] == ENGLISH


@then("the draft is in German")
def _in_german(field: Field) -> None:
    assert field.answer is not None
    assert field.answer["language"] == "de"
    assert detect(field.text) == "de"


@then(parsers.parse('the ticket still belongs to "{name}"'))
def _still_belongs(run: Any, console: Console, name: str) -> None:
    ticket = run(ticket_of(console.env, console.ticket))
    assert ticket["assignee_id"] == str(console.users[name].id)


@then("the reply is refused")
def _reply_refused(console: Console) -> None:
    assert isinstance(console.response, httpx.Response)
    assert console.response.status_code == 422, console.response.text
    assert console.response.json()["error"] == "reply_text_rejected"


@then("the email says that AI helped and that a person checked it")
def _says_that_ai_helped(console: Console) -> None:
    (mail,) = console.port.sent
    assert mail.body_text == (
        f"{ENGLISH}\n\nBest regards, Lee\n\n--\n"
        "Written with the help of AI and checked by a person.\nHarborline Customer Support"
    )


@then(parsers.parse('the request gets status {status:d} with the code "{code}"'))
def _status_and_code(console: Console, status: int, code: str) -> None:
    assert console.response is not None
    assert (console.response.status_code, console.response.json()) == (status, {"error": code})


@then("the page says that there is no draft")
def _page_says_no_draft(field: Field) -> None:
    assert field.answer is not None
    assert (field.answer["status"], field.answer["reason"]) == ("failed", "model_unavailable")
    assert "There is no draft now." in DRAFT_PAGE.read_text(encoding="utf-8")


@then(parsers.parse('the reply field still has "{text}"'))
def _field_still_has(field: Field, text: str) -> None:
    assert field.text == text
