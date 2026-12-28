# ruff: noqa: F403
"""features/19_conversations.feature: no system code reaches the buyer (M10.2)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest
from pytest_bdd import given, parsers, scenario, then, when

from fakes.console_steps import *
from fakes.contacts import BUYER_A
from fakes.intake_env import IntakeEnv
from fakes.m61_env import DraftContext, draft_payload, drive, paragraph
from fakes.m62b_env import checks_of, drafter_finding_tags, guard_requests, parse_guard, reset_guard
from fakes.m63_env import sent_mail


@pytest.fixture(autouse=True)
def _guard_script() -> Iterator[None]:
    reset_guard()
    yield
    reset_guard()


@scenario("19_conversations.feature", "No system code reaches the buyer")
def test_no_system_code_reaches_the_buyer() -> None: ...


@given(parsers.parse('the ERP is seeded with buyer "{buyer}" and verified contact "{email}"'))
def _seeded(buyer: str, email: str) -> None:
    assert (buyer, email.split("@")[0]) == (BUYER_A, "anna.berg")  # the buyer of `drive`


@given(parsers.parse('the agent writes the reply "{text}"'))
def _writes(ctx: dict[str, Any], text: str) -> None:
    def answer(context: DraftContext) -> dict[str, Any]:
        # the one redraft says the status in words, and may write the port codes again
        again = "system_code" in drafter_finding_tags(context.text)
        written = text.replace("IN_PRODUCTION", "in production") if again else text
        return draft_payload([paragraph(s, written) for s in context.subtasks])

    ctx["answer"] = answer


@when("the reply is checked and sent")
def _checked_and_sent(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    body = "Hello,\n\nWhere is our order with PO NH-4471?\n"
    result = run(drive(intake, body, mid="bdd-codes", autonomy="L1", answers=[ctx["answer"]]))
    first, last = sorted(result.drafts, key=lambda d: d["version"])
    assert checks_of(first) == {"system_code"}
    (mail,) = sent_mail(intake)
    # the text that was checked is the text that is sent
    assert mail.body_text == last["body_text"]
    (request,) = guard_requests(result.fast)
    (judged,) = parse_guard(request).paragraphs.values()
    assert judged in mail.body_text
    ctx["body"] = mail.body_text


@then(parsers.parse('the email names "{one}" and "{two}"'))
def _names(ctx: dict[str, Any], one: str, two: str) -> None:
    assert one in ctx["body"]
    assert two in ctx["body"]


@then(parsers.parse('the email contains none of "{one}", "{two}" and "{three}"'))
def _contains_none(ctx: dict[str, Any], one: str, two: str, three: str) -> None:
    assert not [code for code in (one, two, three) if code in ctx["body"]]
