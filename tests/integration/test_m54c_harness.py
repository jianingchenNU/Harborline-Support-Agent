# ruff: noqa: F811, PT018
"""Self-tests of the M5.4c harness (`fakes/m54c_env`): they pass before the implementation.

They pin what the graph tests rely on: the claim arrangement makes the SOP propose exactly one
money action; the in-process commerce-mcp verifies the tokens the API mints; the fault hooks end
a worker call with `SimulatedCrash`; the secret scan finds a planted token.
"""

from __future__ import annotations

import uuid

import pytest

from fakes.m54c_env import CRASH, SO, World, claim_model, typed_error
from fakes.m54c_fixtures import signing_keys, world  # noqa: F401  (pytest fixtures)
from fakes.mcp_write_env import eur

pytestmark = pytest.mark.integration


async def test_the_claim_arrangement_gives_a_read_only_run_one_money_proposal(
    world: World,
) -> None:
    ids, model = await world.claim_mail("1150.00")
    worker = await world.worker("H", model=model)
    # today (M5a) the run ends at a human, with M5.4c it parks; either way the SOP proposed once
    assert await worker.inbound(ids["message_id"]) in {"processed", "parked"}
    assert [c.name for c in world.mcp.write_calls] == []
    proposed = await world.events(ids["ticket_id"], "sop.action_proposed")
    assert len(proposed) == 1
    assert proposed[0].payload["action_type"] == "issue_credit_note"
    assert model.gather_calls  # the SOP ran through the real server over the fake ERP


async def test_fault_hooks_end_the_worker_call_with_a_simulated_crash(world: World) -> None:
    world.mcp.crash_before_call("get_order")

    meta = {"ticket_id": str(uuid.uuid4()), "sender_verified": True, "acting_buyer_id": "B-10421"}
    with pytest.raises(CRASH):
        await world.mcp("get_order", {"ref": SO}, meta=meta)
    result = await world.mcp("get_order", {"ref": SO}, meta=meta)  # the hook was one-shot
    assert not result.is_error


async def test_canned_errors_come_back_as_typed_results(world: World) -> None:
    world.mcp.canned["get_order"] = [typed_error("Conflict", "busy", retryable=True)]
    meta = {"ticket_id": str(uuid.uuid4()), "sender_verified": True, "acting_buyer_id": "B-10421"}
    result = await world.mcp("get_order", {"ref": SO}, meta=meta)
    assert result.is_error
    assert world.mcp.calls[-1].code == "busy" and world.mcp.calls[-1].outcome == "Conflict"


async def test_the_erp_arrangement_moves_the_version_and_books_a_credit_note(
    world: World,
) -> None:
    before = await world.mcp.version()
    await world.mcp.book_credit_note(eur("17500.00"))
    assert int(await world.mcp.version()) == int(before) + 1
    assert len(await world.mcp.credit_notes()) == 1


async def test_the_scan_finds_a_planted_jwt_shape(world: World) -> None:
    hits = await world.scan([], logs=[{"event": "x", "v": "eyJhbGciOi.eyJzdWIiOi.c2lnbmF0dXJl"}])
    assert hits and "JWT-shaped" in hits[0]
    assert await world.scan([], logs=[{"event": "clean"}]) == []


def test_claim_model_quantity_is_in_whole_pieces() -> None:
    model = claim_model(qty=23)
    assert model.extract_facts["claim_lines"] == [{"sku": "P-100", "qty_affected": 23}]
