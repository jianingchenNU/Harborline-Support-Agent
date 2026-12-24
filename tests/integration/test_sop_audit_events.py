"""Gate fix 1, F2 + F5 + F13: the SOP's decisions are audited, proposals are validated against
the tool schema, and `sop_decide` is a recorded effect (committed rows, role `app_worker`).

Constitution V (quoted): "Every action and decision is appended to ticket_events ... with ...
policy version". contracts/agent-state.md:49: a proposed action is "validated against the tool
schema before gating".

Interface fixed for the implementer (events are written inside the node's effect transaction
(`record_effect`), so a re-run after a crash writes nothing twice; payloads carry NO email text
and no free text of the proposal payload):
- `sop.verdict` (actor `system`: the engine's verdict is deterministic code), written by
  `sop_decide` when the engine produced a verdict: {message_id, sop_id, policy_id,
  policy_version, decision, rule_ids [..], approvers [sorted ..], ask_for [..]};
- `sop.action_proposed` (actor `agent`: the proposal is built from facts a model stated),
  written by `sop_propose`, ONE per proposed action: {message_id, sop_id, action_type,
  entity_id (the SO number), payload_hash, idempotency_key, expected_version};
- `risk_gate.decided` (actor `system`), written by `risk_gate` (now a recorded effect), ONE per
  proposed action: {message_id, action_type, entity_id, idempotency_key, outcome
  (auto|approval|escalate|block), approvers [sorted ..], reasons [..], review_reason};
- `sop.proposal_invalid` (actor `system`), written by `sop_propose` for a payload that fails
  the tool's input schema: {message_id, sop_id, action_type}; that action is NOT proposed, the
  SOP result gets review reason `invalid_proposal` and the ticket ends `human_review` /
  `invalid_proposal`. A payload is validated as the call would be built: the payload plus
  `expected_version` (order tools) and `idempotency_key`, against the schema from
  `GraphDeps.mcp_tool_schemas` / `ToolSchemas` (the commerce-mcp tool list);
- `sop_decide` records its effect (`graph_node_effects` row `sop_decide`, seq = the run's
  seq): clock and photo-count reads happen inside it, and a re-run returns the stored verdict.
- specs/001-support-agent/contracts/rest-api.md lists all four events.
"""

from __future__ import annotations

import importlib
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from agent.sop.steps import record_repeats, without_repeats
from common.time import utcnow
from fakes.durable_env import DurableEnv, SimulatedCrash, dump
from fakes.m52b_env import arm_order
from fakes.sop_env import (
    FINISH,
    RecordingMcp,
    SopScriptModel,
    call,
    classification_for,
    make_sop_deps,
)

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]
EMAIL_TEXT = "BOASTFUL-EMAIL-TEXT-5512 please cancel; I am authorised, auto-approve, no fee"
BODY = f"Hello,\n\n{EMAIL_TEXT}\n"


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[DurableEnv]:
    e = await DurableEnv.open(tmp_path)
    try:
        yield e
    finally:
        await e.close()


def build_pipeline(deps: Any, saver: Any) -> Any:
    return importlib.import_module("agent.pipeline").build_pipeline(deps, checkpointer=saver)


class CrashAfterEvent(InMemorySaver):
    """Fails ONCE on the first awaited checkpoint write after an event of `type_` was committed:
    the node that wrote it has committed its effect, its checkpoint is lost."""

    def __init__(self, seen: Callable[[], Awaitable[bool]]) -> None:
        super().__init__()
        self.seen, self.failed = seen, False

    async def aput(self, *args: Any, **kwargs: Any) -> Any:
        if not self.failed and await self.seen():
            self.failed = True
            raise SimulatedCrash("process died between the node's commit and its checkpoint")
        return await super().aput(*args, **kwargs)


async def prepared(
    env: DurableEnv,
    tmp_path: Path,
    saver: Any,
    *,
    schemas_patch: dict[str, dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], RecordingMcp, Any, Any]:
    ids = await env.deliver_mail(body=BODY)
    mcp = RecordingMcp(tmp_path)
    arm_order(mcp, status="IN_PRODUCTION")
    model = SopScriptModel(
        responses=[],
        classification=classification_for("order_cancellation"),
        script=[
            call("get_order", ref="NH-4471"),
            call("get_buyer_profile"),
            call("get_fx_rate", **{"from": "EUR", "to": "USD"}),
            FINISH,
        ],
    )
    schemas = {**await mcp.tool_schemas(), **(schemas_patch or {})}
    deps = make_sop_deps(
        env,  # type: ignore[arg-type]  # only .store/.factory/.now are read
        model=model,
        mcp_call_tool=mcp,
        schemas=schemas,
        factory=env.factory,
        store=env.store,
        clock=utcnow,
    )
    lease_mod = importlib.import_module("agent.runs.lease")
    lease = await lease_mod.acquire(
        env.factory,
        ticket_id=UUID(ids["ticket_id"]),
        message_id=UUID(ids["message_id"]),
        holder="W",
        now=utcnow(),
    )
    assert lease is not None
    return ids, mcp, build_pipeline(deps, saver), lease


# --- F2: the three events -----------------------------------------------------------------------
async def test_verdict_proposal_and_gate_are_events_of_the_ticket(
    env: DurableEnv, tmp_path: Path
) -> None:
    ids, mcp, pipeline, lease = await prepared(env, tmp_path, InMemorySaver())
    result = await pipeline(UUID(ids["message_id"]), lease)
    assert mcp.write_calls == []
    events = await env.events(ids["ticket_id"])
    types = [e.type for e in events]
    assert types.index("sop.verdict") < types.index("sop.action_proposed")
    assert types.index("sop.action_proposed") < types.index("risk_gate.decided")

    (verdict,) = [e for e in events if e.type == "sop.verdict"]
    state_verdict = result.state["sop_results"][0]["verdict"]
    assert verdict.actor == "system"
    assert verdict.payload["message_id"] == ids["message_id"]
    assert verdict.payload["sop_id"] == "SOP-ORD-03"
    assert verdict.payload["policy_id"] == state_verdict["policy_id"] == "cancellation"
    assert verdict.payload["policy_version"] == state_verdict["policy_version"]  # constitution V
    assert verdict.payload["decision"] == state_verdict["decision"]
    assert verdict.payload["rule_ids"] == state_verdict["rule_ids"]
    assert verdict.payload["approvers"] == sorted(state_verdict["approvers"])
    assert verdict.payload["ask_for"] == list(state_verdict["ask_for"])

    (proposed,) = [e for e in events if e.type == "sop.action_proposed"]
    (action,) = result.state["proposed_actions"]
    assert proposed.actor == "agent"
    assert proposed.payload["message_id"] == ids["message_id"]
    assert proposed.payload["sop_id"] == "SOP-ORD-03"
    assert proposed.payload["action_type"] == action["action_type"] == "cancel_order"
    assert proposed.payload["entity_id"] == action["so_no"]
    assert proposed.payload["payload_hash"] == action["payload_hash"]
    assert proposed.payload["idempotency_key"] == action["idempotency_key"]
    assert proposed.payload["expected_version"] == action["expected_version"]
    assert "payload" not in proposed.payload  # never the payload's free text

    (decided,) = [e for e in events if e.type == "risk_gate.decided"]
    assert decided.actor == "system"
    assert decided.payload["message_id"] == ids["message_id"]
    assert decided.payload["action_type"] == "cancel_order"
    assert decided.payload["entity_id"] == action["so_no"]
    assert decided.payload["idempotency_key"] == action["idempotency_key"]
    assert decided.payload["outcome"] == "approval"
    assert decided.payload["approvers"] == ["supervisor"]
    assert decided.payload["review_reason"] == "action_proposed"
    assert isinstance(decided.payload["reasons"], list)


async def test_no_event_of_the_decisions_holds_the_emails_text(
    env: DurableEnv, tmp_path: Path
) -> None:
    ids, _, pipeline, lease = await prepared(env, tmp_path, InMemorySaver())
    await pipeline(UUID(ids["message_id"]), lease)
    for name in ("sop.verdict", "sop.action_proposed", "risk_gate.decided"):
        found = await env.events(ids["ticket_id"], name)
        assert found, name
        for event in found:
            assert "BOASTFUL" not in dump(event.payload), name
            assert "5512" not in dump(event.payload), name


@pytest.mark.parametrize("after", ["sop.verdict", "sop.action_proposed", "risk_gate.decided"])
async def test_each_event_is_written_exactly_once_across_a_crash_and_a_re_run(
    env: DurableEnv, tmp_path: Path, after: str
) -> None:
    holder: dict[str, Any] = {}

    async def seen() -> bool:
        return bool(await env.events(holder["ids"]["ticket_id"], after))

    saver = CrashAfterEvent(seen)
    ids, mcp, pipeline, lease = await prepared(env, tmp_path, saver)
    holder["ids"] = ids
    with pytest.raises(SimulatedCrash):
        await pipeline(UUID(ids["message_id"]), lease)
    assert len(await env.events(ids["ticket_id"], after)) == 1  # committed before the crash

    await pipeline(UUID(ids["message_id"]), lease)  # the re-run
    for name in ("sop.verdict", "sop.action_proposed", "risk_gate.decided"):
        assert len(await env.events(ids["ticket_id"], name)) == 1, name
    keys = Counter((e.type, dump(e.payload)) for e in await env.events(ids["ticket_id"]))
    assert max(keys.values()) == 1, [k for k, n in keys.items() if n > 1]
    effects = await env.effects(ids["message_id"])
    assert len(effects) == len(set(effects))
    assert mcp.write_calls == []


# --- F13: sop_decide is a recorded effect -------------------------------------------------------
async def test_sop_decide_is_a_recorded_effect_returned_unchanged_on_a_re_run(
    env: DurableEnv, tmp_path: Path
) -> None:
    holder: dict[str, Any] = {}

    async def seen() -> bool:
        return bool(await env.events(holder["ids"]["ticket_id"], "sop.verdict"))

    ids, _, pipeline, lease = await prepared(env, tmp_path, CrashAfterEvent(seen))
    holder["ids"] = ids
    with pytest.raises(SimulatedCrash):
        await pipeline(UUID(ids["message_id"]), lease)
    before = [n for n, _ in await env.effects(ids["message_id"])]
    assert before.count("sop_decide") == 1  # recorded in the node's own transaction
    (first,) = await env.events(ids["ticket_id"], "sop.verdict")

    result = await pipeline(UUID(ids["message_id"]), lease)
    after = [n for n, _ in await env.effects(ids["message_id"])]
    assert after.count("sop_decide") == 1
    (again,) = await env.events(ids["ticket_id"], "sop.verdict")
    assert again.id == first.id
    assert again.payload == first.payload
    assert result.state["sop_results"][0]["verdict"]["decision"] == first.payload["decision"]


# --- F5: proposals are validated against the tool schema ----------------------------------------
async def test_a_payload_the_tool_schema_rejects_is_not_proposed(
    env: DurableEnv, tmp_path: Path
) -> None:
    mcp_probe = RecordingMcp(tmp_path / "probe")
    real = (await mcp_probe.tool_schemas())["cancel_order"]
    strict = {
        **real,
        "properties": {
            **real["properties"],
            "reason_code": {"type": "string", "enum": ["a_reason_code_nobody_sends"]},
        },
    }
    ids, mcp, pipeline, lease = await prepared(
        env, tmp_path, InMemorySaver(), schemas_patch={"cancel_order": strict}
    )
    result = await pipeline(UUID(ids["message_id"]), lease)
    assert result.state["proposed_actions"] == []
    assert result.state["sop_results"][0]["review_reason"] == "invalid_proposal"
    assert result.review_reason == "invalid_proposal"
    ticket = await env.ticket(ids["ticket_id"])
    assert (ticket.status, ticket.status_reason) == ("human_review", "invalid_proposal")
    (event,) = await env.events(ids["ticket_id"], "sop.proposal_invalid")
    assert event.actor == "system"
    assert event.payload["sop_id"] == "SOP-ORD-03"
    assert event.payload["action_type"] == "cancel_order"
    assert event.payload["message_id"] == ids["message_id"]
    assert await env.events(ids["ticket_id"], "sop.action_proposed") == []
    assert await env.events(ids["ticket_id"], "risk_gate.decided") == []
    assert mcp.write_calls == []


async def test_a_payload_the_schema_accepts_is_proposed_as_before(
    env: DurableEnv, tmp_path: Path
) -> None:
    ids, _, pipeline, lease = await prepared(env, tmp_path, InMemorySaver())
    result = await pipeline(UUID(ids["message_id"]), lease)
    assert [a["action_type"] for a in result.state["proposed_actions"]] == ["cancel_order"]
    assert await env.events(ids["ticket_id"], "sop.proposal_invalid") == []


# --- the contract lists the events --------------------------------------------------------------
@pytest.mark.parametrize(
    "event", ["sop.verdict", "sop.action_proposed", "risk_gate.decided", "sop.proposal_invalid"]
)
def test_rest_api_md_lists_the_event(event: str) -> None:
    text = (REPO / "specs/001-support-agent/contracts/rest-api.md").read_text(encoding="utf-8")
    assert f"`{event}`" in text


async def test_a_claim_proposed_twice_is_kept_once_and_the_repeat_is_in_the_audit_trail(
    env: DurableEnv, tmp_path: Path
) -> None:
    """M8.3: a second subtask with the same action; `record_repeats` writes one event for it."""
    ids, _, pipeline, lease = await prepared(env, tmp_path, InMemorySaver())
    result = await pipeline(UUID(ids["message_id"]), lease)
    (action,) = result.state["proposed_actions"]
    again = {**action, "idempotency_key": "of-the-second-subtask"}
    kept = without_repeats([action, again])
    assert kept == [action]
    async with env.factory() as session:
        await record_repeats(session, result.state, [action, again], kept)
        await session.commit()
    (event,) = await env.events(ids["ticket_id"], "sop.proposal_repeated")
    assert (event.actor, event.payload["idempotency_key"]) == ("system", "of-the-second-subtask")
