# ruff: noqa: F403
"""features/18_public_demo.feature: the public demo (M9.1).

The owner adds the feature file. Until it is there, nothing is bound here; from that commit on every
scenario is, and `test_feature_collection` counts it."""

from __future__ import annotations

from pytest_bdd import scenario

from fakes.console_steps import *
from fakes.llm_api import REPO
from fakes.public_demo_steps import *

FEATURE = "18_public_demo.feature"

if (REPO / "features" / FEATURE).exists():

    @scenario(FEATURE, "A visitor signs in with one click")
    def test_a_visitor_signs_in_with_one_click() -> None: ...

    @scenario(FEATURE, "Outside the public demo nobody signs in without a token")
    def test_outside_the_public_demo_nobody_signs_in_without_a_token() -> None: ...

    @scenario(FEATURE, "A visitor finishes the damage claim")
    def test_a_visitor_finishes_the_damage_claim() -> None: ...

    @scenario(FEATURE, "A visitor cannot use what has no recorded answer")
    def test_a_visitor_cannot_use_what_has_no_recorded_answer() -> None: ...

    @scenario(FEATURE, "The demo starts again every hour")
    def test_the_demo_starts_again_every_hour() -> None: ...

    @scenario(FEATURE, "Too many requests from one address are refused")
    def test_too_many_requests_from_one_address_are_refused() -> None: ...
