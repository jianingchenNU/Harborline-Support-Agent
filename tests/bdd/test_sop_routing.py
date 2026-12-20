# ruff: noqa: PT018
"""features/03_sop_routing.feature and one scenario of features/12_erp_integration.feature
(M5.2, gate M5a): the four `03` scenarios and `12` "ERP unavailable routes to humans and never
half-writes".

Bound (changelog v1.1.15): "Every intent maps to exactly one SOP", "SOP run records its
version", "Tool outside the allowlist is blocked", "Step budget stops runaway tool loops".
Deferred to M6 as a whole (their steps name a drafted reply; tracked in
test_feature_collection.py, no placeholder passes): "Policy engine, not the model, decides
eligibility" and "Missing required facts trigger a clarifying question".

Everything runs through the real pipeline (signed webhook -> worker job -> graph) with the
`SopScriptModel` fake and `RecordingMcp` (`fakes/sop_env.py`): no network, no real model. The
10-second ERP timeout is shortened by patching `agent.sop.call_tool.TOOL_TIMEOUT_S`; a test in
tests/unit/agent/test_sop_graph_contract.py pins that the real value is 10.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from pytest_bdd import given, parsers, scenario, then, when

from agent.classification import IntentId
from fakes.contacts import ANNA, BUYER_A
from fakes.intake_env import IntakeEnv
from fakes.sop_env import (
    FINISH,
    SO,
    WRITE_TOOLS,
    RecordingMcp,
    SopRun,
    call,
    finish_tool_name,
    process_ticket,
)

F03 = "03_sop_routing.feature"
F12 = "12_erp_integration.feature"


@scenario(F03, "Every intent maps to exactly one SOP")
def test_every_intent_maps_to_exactly_one_sop(backend: Any) -> None: ...


@scenario(F03, "SOP run records its version")
def test_sop_run_records_its_version(backend: Any) -> None: ...


@scenario(F03, "Tool outside the allowlist is blocked")
def test_tool_outside_the_allowlist_is_blocked(backend: Any) -> None: ...


@scenario(F03, "Step budget stops runaway tool loops")
def test_step_budget_stops_runaway_tool_loops(backend: Any) -> None: ...


@scenario(F12, "ERP unavailable routes to humans and never half-writes")
def test_erp_unavailable_routes_to_humans(backend: Any) -> None: ...


@pytest.fixture
def sop_mcp(backend: Any, tmp_path: Path) -> RecordingMcp:
    """A real in-process commerce-mcp over the scenario's ERP (the Fake), recording requests."""
    return RecordingMcp(tmp_path, erp=backend.erp, logistics=backend.logistics)


def registry() -> Any:
    return importlib.import_module("policy.sops.registry")


def intent_of(sop_id: str) -> str:
    from policy.sops.intent_map import load_intent_map

    (intent,) = [i for i, route in load_intent_map().items() if route.sop_id == sop_id]
    return intent


# --- Background (03) --------------------------------------------------------------------------
@given(parsers.parse('SOP registry version "{version}" is loaded'))
def _registry_loaded(ctx: dict[str, Any], version: str) -> None:
    assert registry().default_sop_registry().version == version
    ctx["registry_version"] = version


@given(parsers.parse('the ERP is seeded with buyer "{buyer}" and verified contact "{email}"'))
def _erp_seeded(ctx: dict[str, Any], buyer: str, email: str) -> None:
    # The sender lookup of the pipeline is the FakeContactLookup; its default data is this contact.
    assert (buyer, email) == (BUYER_A, ANNA)
    ctx.update(buyer=buyer, contact=email)


# --- Every intent maps to exactly one SOP -----------------------------------------------------
@then("every intent in the taxonomy maps to exactly one SOP id")
def _every_intent_maps(ctx: dict[str, Any]) -> None:
    from policy.sops.intent_map import load_intent_map

    routes = load_intent_map()
    assert set(routes) == {i.value for i in IntentId}
    sop_ids = [route.sop_id for route in routes.values()]
    assert len(sop_ids) == len(set(sop_ids))  # exactly one SOP id per intent, none shared
    assert set(sop_ids) <= registry().default_sop_registry().ids()


@then("every SOP declares a version, a tool allowlist, required facts and a policy id")
def _every_sop_declares(ctx: dict[str, Any]) -> None:
    data = yaml.safe_load(Path(registry().REGISTRY_FILE).read_text(encoding="utf-8"))
    for sop_id, entry in data["sops"].items():
        assert {"version", "read_tools", "required_facts", "policy_id"} <= set(entry), sop_id
    known = importlib.import_module("policy").default_registry().ids()
    for spec in registry().default_sop_registry().specs():
        assert spec.version and isinstance(spec.read_tools, tuple), spec.sop_id
        assert isinstance(spec.required_facts, tuple), spec.sop_id
        assert spec.policy_id == "none" or spec.policy_id in known, spec.sop_id  # ruling 1


# --- Arranging the fake model -----------------------------------------------------------------
@given(parsers.parse('the fake model in SOP "{sop_id}" tries to call "{tool}"'))
def _model_tries(ctx: dict[str, Any], sop_id: str, tool: str) -> None:
    ctx.update(intent=intent_of(sop_id), sop_id=sop_id)
    ctx["script"] = [call(tool, so_no=SO, amount=100), FINISH]


@given(parsers.parse('the fake model in SOP "{sop_id}" keeps calling "{tool}" repeatedly'))
def _model_keeps_calling(ctx: dict[str, Any], sop_id: str, tool: str) -> None:
    ctx.update(intent=intent_of(sop_id), sop_id=sop_id, tool=tool, repeat_last=True)
    ctx["script"] = [call(tool, so_no=SO)]


@given("the ERP does not respond within 10 seconds")
def _erp_hangs(sop_mcp: RecordingMcp, monkeypatch: pytest.MonkeyPatch) -> None:
    call_tool = importlib.import_module("agent.sop.call_tool")
    monkeypatch.setattr(call_tool, "TOOL_TIMEOUT_S", 0.05)  # the real value is 10 s (unit test)
    sop_mcp.mode = "hang"


# --- When -------------------------------------------------------------------------------------
def _process(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], mcp: RecordingMcp, **kw: Any
) -> None:
    ctx["run"] = run(
        process_ticket(
            intake,
            mcp,
            intent=ctx.get("intent", "order_status"),
            script=ctx.get("script"),
            repeat_last=ctx.get("repeat_last", False),
            **kw,
        )
    )


@when(parsers.parse('a ticket with intent "{intent}" is processed'))
def _ticket_with_intent(
    intake: IntakeEnv,
    run: Callable[[Any], Any],
    ctx: dict[str, Any],
    sop_mcp: RecordingMcp,
    intent: str,
) -> None:
    ctx["intent"] = intent
    _process(intake, run, ctx, sop_mcp)


@when("the ticket is processed")
def _ticket_processed(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], sop_mcp: RecordingMcp
) -> None:
    _process(intake, run, ctx, sop_mcp)


@when("an order status ticket is processed")
def _order_status_ticket(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], sop_mcp: RecordingMcp
) -> None:
    ctx["intent"] = "order_status"
    _process(intake, run, ctx, sop_mcp)


# --- Then -------------------------------------------------------------------------------------
@then(
    parsers.parse(
        'ticket_events contain "{event}" with sop_id "{sop_id}" and sop_version "{version}"'
    )
)
def _events_contain(ctx: dict[str, Any], event: str, sop_id: str, version: str) -> None:
    run: SopRun = ctx["run"]
    matching = [
        e
        for e in run.events_of(event)
        if (e.payload["sop_id"], e.payload["sop_version"]) == (sop_id, version)
    ]
    assert len(matching) == 1
    assert version == ctx["registry_version"]


@then(parsers.parse('the call is blocked with reason "{reason}"'))
def _call_blocked(ctx: dict[str, Any], reason: str) -> None:
    run: SopRun = ctx["run"]
    blocked = [c for c in run.calls if c["outcome"] == "refused"]
    assert blocked and all(c["error_type"] == reason for c in blocked)
    assert blocked[0]["name"] == "issue_refund"


@then(parsers.parse('no request reaches the MCP server for "{tool}"'))
def _no_request_for(ctx: dict[str, Any], tool: str) -> None:
    run: SopRun = ctx["run"]
    assert run.events_of("sop.started"), "the SOP never ran: this would pass for nothing"
    assert run.mcp.count(tool) == 0
    assert tool in WRITE_TOOLS and run.mcp.write_calls == []
    assert tool not in {n for names in run.model.bound_history for n in names}  # not even offered
    assert finish_tool_name() in run.model.bound_history[0]  # the model was in a gather turn


@then(parsers.parse('the ticket carries flag "{flag}"'))
def _ticket_flag(ctx: dict[str, Any], flag: str) -> None:
    run: SopRun = ctx["run"]
    assert flag in run.ticket.flags
    assert run.events_of("sop.tool_not_allowed")  # the flag is explained by an event


@then(parsers.parse("at most {limit:d} tool calls are executed"))
def _at_most_calls(ctx: dict[str, Any], limit: int) -> None:
    run: SopRun = ctx["run"]
    assert 1 <= len(run.mcp.calls) <= limit
    assert {c.name for c in run.mcp.calls} == {ctx["tool"]}
    assert run.mcp.write_calls == []


@then(parsers.re(r'the ticket status is "(?P<status>[a-z_]+)" with reason "(?P<reason>[a-z_]+)"$'))
def _status_with_reason(ctx: dict[str, Any], status: str, reason: str) -> None:
    run: SopRun = ctx["run"]
    assert (run.ticket.status, run.ticket.status_reason) == (status, reason)
    assert run.result.review_reason == reason
    assert run.mcp.write_calls == []  # never half-writes: no write request in any run
    assert run.proposed_actions == []


@then(parsers.parse('the tool result is error type "{error_type}"'))
def _tool_result_error(ctx: dict[str, Any], error_type: str) -> None:
    run: SopRun = ctx["run"]
    assert run.mcp.calls, "no request was made to the ERP"
    errors = [c for c in run.calls if c["outcome"] == "error"]
    assert errors and all(c["error_type"] == error_type for c in errors)
