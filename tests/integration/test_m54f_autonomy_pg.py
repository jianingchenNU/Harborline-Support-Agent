# ruff: noqa: F811
"""M5.4f: the per-intent autonomy through the real graph (dev Postgres, `fakes.m54c_env.World`),
and the second line of defence: an `auto` gate outcome on an R2/R3 write never executes while
commerce-mcp's `MCP_AUTO_EXECUTE_ACTIONS` allowlist is empty.

m5b-plan 4.8: `risk_gate` reads `GraphDeps.autonomy_for` instead of `spec.default_autonomy`.
m5b-plan 4.2 rules 6/7 and 10: an `auto` outcome on R2/R3 goes to `request_approval` (a token of an
approved request is the only way a money write leaves the worker); the commerce-mcp allowlist is
empty by default (mandate 2026-12-19: "Auto-execution allowlist empty by default; no real money
path"), so a token-free R2/R3 call is refused by the server as well.

Fixed here: `World.open(autonomy_for=...)` hands the callable to `GraphDeps.autonomy_for` of every
worker (`fakes.m54c_env`); the gate's decision of each action is the event `risk_gate.decided`
(existing) with `outcome` and `reasons`.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from fakes.classify_env import classification_response
from fakes.erp_builders import idem_key
from fakes.m54b_env import SigningKeys
from fakes.m54b_fixtures import signing_keys  # noqa: F401  (pytest fixture)
from fakes.m54c_env import SO, PhotosOnEveryTicket, World
from fakes.mcp_write_env import WriteEnv, eur

pytestmark = pytest.mark.integration

SMALL = "50.00"  # one P-100 piece: EUR 50.00 = USD 54, inside the USD 200 auto band


def l3_for(intent: str) -> Callable[[str], str]:
    def autonomy_for(asked: str) -> str:
        return "L3" if asked == intent else "L0"

    return autonomy_for


async def open_world(
    tmp_path: Path, keys: SigningKeys, autonomy_for: Callable[[str], str] | None
) -> World:
    return await World.open(
        tmp_path, keys, autonomy_for=autonomy_for, evidence=PhotosOnEveryTicket(2)
    )


async def decided(world: World, ticket_id: str) -> list[dict[str, Any]]:
    return [e.payload for e in await world.events(ticket_id, "risk_gate.decided")]


async def test_the_workers_deps_carry_the_override(
    tmp_path: Path, signing_keys: SigningKeys
) -> None:
    f = l3_for("damage_claim")
    world = await open_world(tmp_path, signing_keys, f)
    try:
        worker = await world.worker("W1")
        assert worker.deps.autonomy_for is f
    finally:
        await world.close()


async def test_l3_for_damage_claim_reaches_the_gate_through_the_graph_and_nothing_executes(
    tmp_path: Path, signing_keys: SigningKeys
) -> None:
    """(2)/(3): the gate of the run is judged at L3 (no `below_autonomy_band` reason), yet nothing
    is written. M6.1c: the worker now reads the buyer's real 30-day total (0), so the verdict is
    `auto_approve` and the gate's outcome `auto` (reason `autonomy_band`); both allowlists are
    empty, so the money action goes to a request and waits; the ERP has no credit note.
    (Before M6.1c the fail-closed total made the verdict `needs_approval`.)"""
    world = await open_world(tmp_path, signing_keys, l3_for("damage_claim"))
    try:
        p = await world.park(SMALL, intent="damage_claim", photos=2, claim_type="damage")
        events = await decided(world, p.ids["ticket_id"])
        assert [(e["action_type"], e["outcome"], e["reasons"]) for e in events] == [
            ("issue_credit_note", "auto", ["autonomy_band"])
        ]
        assert world.mcp.write_calls == []  # nothing executed: the allowlists are empty
        assert await world.mcp.credit_notes() == []
        assert await world.mcp.refunds() == []
        row = await world.row(p.approval_id)
        assert row["status"] == "awaiting_approval"
        assert (await world.durable.ticket(p.ids["ticket_id"])).status == "awaiting_approval"
    finally:
        await world.close()


async def test_without_the_override_the_same_mail_is_an_approval_outcome(
    tmp_path: Path, signing_keys: SigningKeys
) -> None:
    world = await open_world(tmp_path, signing_keys, None)
    try:
        p = await world.park(SMALL, intent="damage_claim", photos=2, claim_type="damage")
        events = await decided(world, p.ids["ticket_id"])
        assert [e["outcome"] for e in events] == ["approval"]
        assert events[0]["reasons"] == ["below_autonomy_band"]  # M6.1c: the verdict is auto_approve
        assert world.mcp.write_calls == []
    finally:
        await world.close()


async def test_an_override_for_another_intent_does_not_reach_a_damage_claim(
    tmp_path: Path, signing_keys: SigningKeys
) -> None:
    world = await open_world(tmp_path, signing_keys, l3_for("refund_request"))
    try:
        p = await world.park(SMALL, intent="damage_claim", photos=2, claim_type="damage")
        events = await decided(world, p.ids["ticket_id"])
        assert [e["outcome"] for e in events] == ["approval"]
    finally:
        await world.close()


async def test_a_run_flag_beats_the_override_through_the_graph(
    tmp_path: Path, signing_keys: SigningKeys
) -> None:
    """(4) through the graph: an unverified or flagged run is never `auto`, whatever the level.
    The buyer flag `injection_suspected` comes from the classification of the message."""
    world = await open_world(tmp_path, signing_keys, l3_for("damage_claim"))
    try:
        ids, model = await world.claim_mail(
            SMALL, intent="damage_claim", photos=2, claim_type="damage"
        )
        model.classification = classification_response(
            "damage_claim", 0.93, evidence="the thing", injection_suspected=True
        )
        worker = await world.worker("W1", model=model)
        await worker.inbound(ids["message_id"])
        events = await decided(world, ids["ticket_id"])
        assert all(e["outcome"] != "auto" for e in events)
        assert world.mcp.write_calls == []
    finally:
        await world.close()


# --- the server side: empty allowlist, no token, no write -----------------------------------------
async def test_commerce_mcp_refuses_a_token_free_credit_note_at_l3_with_an_empty_allowlist(
    tmp_path: Path,
) -> None:
    """The second line: even with `_meta.autonomy` "L3" and an `auto_approve` verdict (a claim of
    EUR 50.00), `issue_credit_note` without an approval token is `Unauthorized` and writes nothing
    while `Deps.auto_execute` is empty (the default)."""
    wenv = WriteEnv(tmp_path)
    assert wenv.auto_execute == frozenset()
    claim_id = await wenv.claim_for(SO, eur(SMALL))
    args = await wenv.credit_args(idem_key("m54f"), eur(SMALL), claim_id=claim_id)
    error = await wenv.err("issue_credit_note", args, extra_meta={"autonomy": "L3"})
    assert error["type"] == "Unauthorized"
    assert error["details"]["code"] == "token_required"
    assert await wenv.credit_notes() == []
    assert "create_credit_note" not in wenv.erp.calls
