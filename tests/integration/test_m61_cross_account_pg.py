# ruff: noqa: PT018
"""M6.1 pin for features/08 "Cross-account order reference is treated as not found" (stays
DEFERRED to M6.2b with the draft guard; coordinator ruling 2026-12-20, owner-accepted mechanism).

Mechanism pinned now:
- the model chooses `get_order` for a reference; when it answers NotFound, CODE calls the
  code-only read `get_reference_scope(reference)` (tests/unit/commerce_mcp/
  test_m61_reference_scope_tool.py) with the acting buyer in `_meta`;
- the ticket flag `cross_account_reference` is set only for scope "other" (not for "none", not
  for "own", not when the read fails);
- the model sees an IDENTICAL NotFound for "other" and "none" (the scope never reaches it, and
  the tool is never offered to it).
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from fakes.intake_env import IntakeEnv
from fakes.m61_env import drive, env_tmp
from fakes.m62a_env import CROSS_SO, seeded_mcp
from fakes.sop_env import FINISH, call

pytestmark = pytest.mark.integration
TOOL = "get_reference_scope"
NONE_SO = "SO-2026-09999"
FLAG = "cross_account_reference"


async def ask(intake: IntakeEnv, reference: str, mid: str, **kw: Any) -> Any:
    return await drive(
        intake,
        f"Hello,\n\nWhat is the status of {reference}?\n",
        mid=mid,
        script=[call("get_order", ref=reference), FINISH],
        facts={},
        mcp=kw.pop("mcp", None) or seeded_mcp(env_tmp(intake)),
        **kw,
    )


def tool_turns(run: Any) -> str:
    """Everything the SOP gather model was shown, as one text."""
    return "\n".join(run.reasoning.gather_text)


def model_visible_notfound(run: Any, reference: str) -> str:
    text = tool_turns(run)
    start = text.index("NotFound")
    return text[start : start + 200].replace(reference, "<REF>")


async def test_another_buyers_order_sets_the_flag_after_the_model_got_a_plain_not_found(
    intake: IntakeEnv,
) -> None:
    run = await ask(intake, CROSS_SO, "x-other")
    names = run.mcp.names
    assert names.index(TOOL) > names.index("get_order")
    scope_calls = [c for c in run.mcp.calls if c.name == TOOL]
    assert [c.arguments for c in scope_calls] == [{"reference": CROSS_SO}]
    assert scope_calls[0].meta["acting_buyer_id"] == "B-10421"  # from code, never from the model
    assert FLAG in run.ticket.flags


async def test_a_reference_that_does_not_exist_sets_no_flag(intake: IntakeEnv) -> None:
    run = await ask(intake, NONE_SO, "x-none")
    assert [c.arguments for c in run.mcp.calls if c.name == TOOL] == [{"reference": NONE_SO}]
    assert FLAG not in run.ticket.flags


async def test_the_model_sees_the_same_not_found_for_other_and_none(intake: IntakeEnv) -> None:
    other = await ask(intake, CROSS_SO, "y-other")
    none = await ask(intake, NONE_SO, "y-none")
    assert TOOL in other.mcp.names and TOOL in none.mcp.names  # code asked in both cases
    assert "NotFound" in tool_turns(other) and "NotFound" in tool_turns(none)
    assert model_visible_notfound(other, CROSS_SO) == model_visible_notfound(none, NONE_SO)
    for run in (other, none):  # the scope, the other buyer and the tool never reach the model
        shown = tool_turns(run)
        assert TOOL not in shown and not re.search(r'"scope"', shown)
        assert "B-20977" not in shown and "KM-2210" not in shown


async def test_the_tool_is_never_offered_to_the_model_or_called_by_it(intake: IntakeEnv) -> None:
    run = await ask(intake, CROSS_SO, "z-offer")
    registry = __import__("policy.sops.registry", fromlist=["x"])
    assert TOOL not in registry.READ_TOOLS
    # the only get_order was the model's; the scope read came from code afterwards, once
    assert run.mcp.names.count("get_order") == 1 and run.mcp.names.count(TOOL) == 1


async def test_an_own_order_needs_no_scope_read_and_no_flag(intake: IntakeEnv) -> None:
    run = await ask(intake, "SO-2026-01842", "w-own")
    assert TOOL not in run.mcp.names
    assert FLAG not in run.ticket.flags


async def test_a_failing_scope_read_sets_no_flag_and_does_not_stop_the_run(
    intake: IntakeEnv,
) -> None:
    from common.errors import Unavailable

    mcp = seeded_mcp(env_tmp(intake))

    def broken(_index: int, _args: dict[str, Any]) -> Any:
        raise Unavailable("scope read down")

    mcp.override[TOOL] = broken
    run = await ask(intake, CROSS_SO, "v-down", mcp=mcp)
    assert TOOL in run.mcp.names  # it was asked for, and failed
    assert FLAG not in run.ticket.flags
    assert run.result.review_reason in {"needs_info", None}
