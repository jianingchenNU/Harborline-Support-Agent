"""SOP dev tuning 2, through the real pipeline: forced tool choice only where supported, thinking
off for the gather call, and a text-only turn finishes gathering.

Plan: sop_gather "one ProposedToolCall or finish per turn (forced tool choice, thinking off)".
Researcher, verified 2026-12-20: Sonnet 5.5 rejects tool_choice "any" (400); with forcing off
("auto") a turn may answer with text only. Agent decisions: `sop_gather` asks the router for its
model with `thinking_off=True` and binds `tool_choice` = `gather_tool_choice(router.model_id(
spec.gather_model))`; a turn with no tool call is `finish_gathering` (it counts as a turn, its
text is never a fact, never a tool call); the run goes on to sop_extract/sop_decide.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agent.llm.router import StaticModelRouter
from fakes.intake_env import IntakeEnv
from fakes.m52_env import run_mail
from fakes.sop_env import FINISH, RecordingMcp, SopScriptModel, TextOnly, call

pytestmark = pytest.mark.integration

HAIKU, SONNET = "claude-haiku-5-5", "claude-sonnet-5-5"


@pytest.fixture
def mcp(tmp_path: Path) -> RecordingMcp:
    return RecordingMcp(tmp_path)


class WatchedRouter(StaticModelRouter):
    """A static router that records how each role's model was asked for."""

    def __init__(self, model: Any, ids: dict[str, str]) -> None:
        super().__init__({"fast": model, "reasoning": model}, model_ids=ids)
        self.asked: list[tuple[str, bool]] = []

    def get(self, role: Any, *, thinking_off: bool = False) -> Any:
        self.asked.append((role, thinking_off))
        return super().get(role, thinking_off=thinking_off)


def script_model(script: list[Any]) -> SopScriptModel:
    from fakes.sop_env import classification_for

    return SopScriptModel(
        responses=[], classification=classification_for("order_status"), script=script
    )


async def run(intake: IntakeEnv, mcp: RecordingMcp, ids: dict[str, str], script: list[Any]) -> Any:
    model = script_model(script)
    router = WatchedRouter(model, ids)
    result = await run_mail(
        intake, mcp, mid="tc-1", intent="order_status", model=model, router=router, script=script
    )
    return result, router


async def test_a_model_that_supports_forcing_is_bound_with_any(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    run_ = await run(
        intake,
        mcp,
        {"fast": HAIKU, "reasoning": HAIKU},
        [call("get_order", ref="NH-4471"), FINISH],
    )
    result, _ = run_
    assert result.model.tool_choices
    assert set(result.model.tool_choices) == {"any"}


async def test_claude_sonnet_is_bound_with_auto_never_any(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    result, _ = await run(
        intake,
        mcp,
        {"fast": HAIKU, "reasoning": SONNET},
        [call("get_order", ref="NH-4471"), FINISH],
    )
    assert result.model.tool_choices
    assert set(result.model.tool_choices) == {"auto"}


async def test_an_unknown_model_is_bound_with_auto(intake: IntakeEnv, mcp: RecordingMcp) -> None:
    result, _ = await run(
        intake,
        mcp,
        {"fast": "claude-new-7", "reasoning": "claude-new-7"},
        [call("get_order", ref="NH-4471"), FINISH],
    )
    assert set(result.model.tool_choices) == {"auto"}


async def test_the_gather_model_is_asked_for_with_thinking_off_and_no_other_use_is(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    result, router = await run(
        intake,
        mcp,
        {"fast": HAIKU, "reasoning": SONNET},
        [call("get_order", ref="NH-4471"), FINISH],
    )
    gather_role = "reasoning"  # the registry's gather_model of SOP-ORD-01 at this commit
    from policy.sops.registry import default_sop_registry

    assert default_sop_registry().get("SOP-ORD-01").gather_model == gather_role
    turns = len(result.model.gather_calls)
    assert turns >= 2
    assert router.asked.count((gather_role, True)) == turns  # each gather turn, thinking off
    # the classifier (fast) is never asked for with thinking off through the router
    assert ("fast", True) not in router.asked


async def test_a_text_only_turn_finishes_gathering_and_the_run_goes_on(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    ids = {"fast": HAIKU, "reasoning": SONNET}
    result, _ = await run(
        intake,
        mcp,
        ids,
        [call("get_order", ref="NH-4471"), TextOnly("It shipped, SHIPPED-CLAIM-77")],
    )
    run_result = result.sop_results[0]
    assert run_result["path"][-3:] == ["sop_extract", "sop_decide", "sop_propose"]
    assert run_result["path"].count("sop_gather") == 2  # the text-only turn counted as a turn
    assert result.mcp.names == ["get_order"]  # the text was never a tool call
    assert "SHIPPED-CLAIM-77" not in str(run_result["facts"])  # nor a fact
    assert len(result.model.gather_calls) == 2


async def test_a_text_only_first_turn_leaves_the_facts_missing_for_a_human(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    result, _ = await run(
        intake, mcp, {"fast": HAIKU, "reasoning": SONNET}, [TextOnly("I think it is fine")]
    )
    assert result.mcp.names == []
    assert (result.ticket.status, result.ticket.status_reason) == ("human_review", "needs_info")
