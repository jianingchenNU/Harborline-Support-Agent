# ruff: noqa: F403
"""features/17_live_demo.feature: live mode, the sender checked again, and traces (M8)."""

from __future__ import annotations

from pytest_bdd import scenario

from fakes.console_steps import *
from fakes.live_demo_steps import *

FEATURE = "17_live_demo.feature"


@scenario(FEATURE, "Without live mode nobody writes as a buyer and no live model is called")
def test_without_live_mode_nobody_writes_as_a_buyer() -> None: ...


@scenario(FEATURE, "A mail written as a buyer is handled like a real mail")
def test_a_mail_written_as_a_buyer_is_handled_like_a_real_mail() -> None: ...


@scenario(FEATURE, "A call that could pass the daily limit is not made")
def test_a_call_that_could_pass_the_daily_limit_is_not_made() -> None: ...


@scenario(FEATURE, "The cost of the day survives a restart")
def test_the_cost_of_the_day_survives_a_restart() -> None: ...


@scenario(FEATURE, "Everybody sees that live mode is on and what it has cost")
def test_everybody_sees_live_mode_and_its_cost() -> None: ...


@scenario(FEATURE, "A sender who is now a known contact can be answered")
def test_a_sender_who_is_now_known_can_be_answered() -> None: ...


@scenario(FEATURE, "A sender who is still unknown stays unanswered")
def test_a_sender_who_is_still_unknown_stays_unanswered() -> None: ...


@scenario(FEATURE, "A trace shows the work and no text of the customer")
def test_a_trace_shows_the_work_and_no_text_of_the_customer() -> None: ...
