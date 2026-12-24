# ruff: noqa: F403
"""features/16_model_check_and_drafts.feature: the model judges statements, and a person can ask for
a draft (M8.0, M8.0b)."""

from __future__ import annotations

from pytest_bdd import scenario

from fakes.console_steps import *
from fakes.draft_request_steps import *
from fakes.model_check_steps import *
from fakes.reply_steps import *

FEATURE = "16_model_check_and_drafts.feature"


@scenario(FEATURE, "A promise the facts do not support goes to a person")
def test_a_promise_the_facts_do_not_support_goes_to_a_person() -> None: ...


@scenario(FEATURE, "The model gives a person advice and does not stop him")
def test_the_model_gives_a_person_advice_and_does_not_stop_him() -> None: ...


@scenario(FEATURE, "A person asks for a draft on a ticket the agent declined to answer")
def test_a_person_asks_for_a_draft_on_a_ticket_the_agent_declined_to_answer() -> None: ...


@scenario(FEATURE, "The draft is in the buyer's language")
def test_the_draft_is_in_the_buyers_language() -> None: ...


@scenario(FEATURE, "An instruction does not approve an amount")
def test_an_instruction_does_not_approve_an_amount() -> None: ...


@scenario(FEATURE, "A reply made from a draft says that AI helped")
def test_a_reply_made_from_a_draft_says_that_ai_helped() -> None: ...


@scenario(FEATURE, "Only the person who has the ticket asks for a draft")
def test_only_the_person_who_has_the_ticket_asks_for_a_draft() -> None: ...


@scenario(FEATURE, "Without an answer of the model the person's text stays")
def test_without_an_answer_of_the_model_the_persons_text_stays() -> None: ...
