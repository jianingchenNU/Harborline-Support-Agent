# ruff: noqa: S608
"""Environment of the M5.4c tests: the approval graph end to end on COMMITTED rows of the dev
Postgres (worker as `app_worker`, api as `app_api`, schema owner `app` for arrangement; owner
ruling R6), with an in-process commerce-mcp on the FakeErpAdapter that verifies the REAL tokens
the API mints.

Owner decisions these tests rest on (quoted):
- ruling B: "fenced lease; exactly-once node effects (app.graph_node_effects)";
- ruling C: "lg_checkpoints accessible by app_worker only; the approval token is never in a
  checkpoint (resume value carries only the approval id)";
- mandate (2026-12-19): "exactly-once execution after resume ... no token in checkpoints or logs
  ... Revalidate on fresh ERP facts. Auto-execution allowlist empty by default; no real money
  path".

Pieces (plan §11.3 T-RES-2, S15 harness):
- `McpWorld`: commerce-mcp (`commerce_mcp.server` over the FakeErpAdapter, in-memory store, the
  keys the API signs with, an injectable clock) behind the worker's `mcp_call_tool`, with the
  fault hooks the plan names, kept in tests and never in a runtime image:
    `fail_after_begin_write`  the store raises right after `begin_write` committed (C2);
    `fail_after_erp_commit`   the ERP raises right after it committed, before `complete_write`
                              (C3);
    `crash_before_call`       the worker dies before sending (C1, C8 on a read);
    `crash_after_ok`          the worker dies after commerce-mcp answered ok (C4);
    `clock`                   `TestClock`: `clock.advance(31)` moves past the 30 s pending window;
  When a hook fires, the wrapper ends the worker call with `SimulatedCrash`: the worker "died"
  and never saw the answer. `canned[tool]` queues typed error results (T-EXE-1).
- `CrashingSaver`: the worker's `AsyncPostgresSaver` that fails the n-th awaited checkpoint write
  after `arm(n)` (the node's effect is committed, its checkpoint is not: C0, C5, C7b) and the
  tables of a forced failure.
- `World`: the durable env + the API app (`fakes.m54b_env.Env`, recording resume enqueuer) +
  `McpWorld`; `park()` delivers a claim mail and runs the inbound job to the interrupt;
  `approve()` gives the keys through the API; `resume()` runs the resume job; `scan()` looks for a
  secret in every checkpoint table, effect, event, request and decision row.

Interfaces these tests FIX for the implementer (m5b-plan leaves them open; see the module
docstrings of the test files for the rest):
- `worker.main.resume_approval(ctx, approval_id: str) -> str`, ctx keys as the inbound job
  (`session_factory`, `pipeline`, `holder`, `lease_duration`, `clock`);
- `worker.main.process_inbound_message` returns "parked" when the run ended at the interrupt;
- `agent.nodes.request_approval.approval_id_for(message_id, round) -> UUID` (= uuid5 of the
  plan's `APPROVAL_NS` and `f"{message_id}:{round}"`);
- thread id `f"{ticket_id}:{message_id}"`; GRAPH_VERSION "1.2".
"""

from __future__ import annotations

import asyncio
import importlib
import json
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from mcp import Client
from mcp.types import CallToolResult, TextContent
from psycopg import AsyncConnection
from psycopg.conninfo import make_conninfo
from psycopg.rows import DictRow, dict_row
from sqlalchemy import text

from commerce_mcp.store import InMemoryMcpStore
from common.errors import Unavailable
from common.money import Money
from common.time import utcnow
from fakes.contacts import FakeContactLookup, contacts_for
from fakes.durable_env import (
    SCHEMA,
    DurableEnv,
    HookedChatModel,
    SimulatedCrash,
    worker_dsn,
)
from fakes.m52b_claims_env import add_photos, buyer_facts, claim_script, damage_photos
from fakes.m54b_env import Env as ApiEnv
from fakes.m54b_env import ResumeRecorder, SigningKeys, User
from fakes.mcp_write_env import TestClock, WriteEnv, eur
from fakes.sop_env import (
    WRITE_TOOLS,
    SleepRecorder,
    SopScriptModel,
    classification_for,
    make_sop_deps,
)

SO = "SO-2026-01842"
PO = "NH-4471"
BUYER = "B-10421"
JWT_SHAPE = re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]+")
ROLES: dict[str, list[str]] = {"sam": ["supervisor"], "fei": ["finance"], "lee": ["specialist"]}
UNIT_PRICE_MINOR = 5000  # P-100 on the seeded order: EUR 50.00 each
# the in-node waits of `execute_actions` after a transient outcome (plan §4.4 step 4)
RETRY_WAITS = (2.0, 4.0, 8.0, 16.0, 16.0)


# --- commerce-mcp in-process ---------------------------------------------------------------
class WorkerDied(BaseException):
    """The worker process "died" inside a commerce-mcp call. A `BaseException` on purpose: the
    SOP's read-tool wrapper turns every `Exception` into an `Unavailable` result, so a crash
    made of an `Exception` would be absorbed there and never reach the run's caller as a death
    does. The checkpointer's `SimulatedCrash` (an `Exception`) is raised outside such wrappers."""


CRASH = (SimulatedCrash, WorkerDied)  # `pytest.raises(CRASH)`: any simulated process death


class KeysSigner:
    """What `WriteEnv` needs of a signer: the verify keys of the API's test signing key."""

    def __init__(self, keys: SigningKeys) -> None:
        self._keys = keys
        self.kid = keys.kid

    def keyset(self) -> Any:
        return self._keys.keyset()


def typed_error(
    type_: str,
    code: str | None,
    message: str = "simulated",
    *,
    retryable: bool = False,
    **details: Any,
) -> CallToolResult:
    """A tool error as commerce-mcp returns it (`details.code` is the typed code, plan S4)."""
    body_details = {**details, **({"code": code} if code is not None else {})}
    body = {
        "error": {
            "type": type_,
            "message": message,
            "retryable": retryable,
            "details": body_details,
        }
    }
    return CallToolResult(
        content=[TextContent(type="text", text=message)], structured_content=body, is_error=True
    )


def ok_write(structured: dict[str, Any]) -> CallToolResult:
    return CallToolResult(content=[], structured_content=structured, is_error=False)


@dataclass
class McpCall:
    name: str
    arguments: dict[str, Any]  # with the approval token replaced
    token_sent: bool
    meta: dict[str, Any]
    outcome: str = "pending"  # "ok" or the error type
    code: str | None = None
    result: dict[str, Any] | None = None


class HookedStore(InMemoryMcpStore):
    """`InMemoryMcpStore` with the `fail_after_begin_write` hook (C2): the row and the burned
    jti are committed, then the server fails before the ERP is called."""

    def __init__(self, world: McpWorld) -> None:
        super().__init__()
        self._world = world

    async def begin_write(self, **kwargs: Any) -> None:
        await super().begin_write(**kwargs)
        if self._world.fail_after_begin_write:
            self._world.fail_after_begin_write = False
            self._world.fired = "after_begin_write"
            raise RuntimeError("fault hook: the server died after begin_write")


class PhotosOnEveryTicket:
    """`Deps.evidence` of a world whose damage claims carry `count` photos on every ticket (the
    server counts the ticket's attachments; the harness stores them on the worker side)."""

    def __init__(self, count: int = 2) -> None:
        self.n = count

    async def count(self, *, ticket_id: str, acting_buyer_id: str) -> int:
        return self.n


class McpWorld:
    def __init__(
        self,
        tmp_path: Path,
        keys: SigningKeys | None = None,
        *,
        signer: Any = None,
        paid_minor: int = 1_840_000,
        version: int = 7,
        delivered_on: date | None = None,
        overpaid_minor: int = 0,
        store: Any = None,
        auto_execute: Iterable[str] = (),
        evidence: Any = None,
        erp_clock: Any = None,
    ) -> None:
        """`keys`: the verify keys of the API's signing key (graph tests); `signer`: a
        `TestSigner` instead (commerce-mcp-level tests that mint their own tokens)."""
        self.clock = TestClock()
        self.fail_after_begin_write = False
        self.fired: str | None = None
        self.calls: list[McpCall] = []
        self.canned: dict[str, list[CallToolResult | None]] = {}
        self.crash_before: tuple[str, int] | None = None  # (tool, n-th call of it)
        self.crash_after_ok = False
        self.on_call: Callable[[McpCall], Awaitable[None]] | None = None
        tmp_path.mkdir(parents=True, exist_ok=True)
        erp: Any = None
        logistics: Any = None
        if overpaid_minor:
            erp, logistics = self._overpaid_erp(
                tmp_path, paid_minor, version, delivered_on, overpaid_minor
            )
        self.wenv = WriteEnv(
            tmp_path,
            signer=signer if signer is not None else KeysSigner(keys),  # type: ignore[arg-type]
            clock=self.clock,
            store=store if store is not None else HookedStore(self),
            paid_minor=paid_minor,
            version=version,
            delivered_on=delivered_on,
            erp=erp,
            logistics=logistics,
            auto_execute=auto_execute,
            evidence=evidence,
            **({"erp_clock": erp_clock} if erp_clock is not None else {}),
        )
        self.erp, self.server = self.wenv.erp, self.wenv.server

    def _overpaid_erp(
        self, tmp_path: Path, paid_minor: int, version: int, delivered_on: date | None, extra: int
    ) -> tuple[Any, Any]:
        """The seeded order with payments `extra` beyond what the order is worth and what is
        invoiced: paid stays `paid_minor`, the buyer overpaid `extra` (D-OVERPAY: paid -
        max(total, invoiced) - refunded)."""
        from erp_gateway.fake import FakeErpAdapter
        from erp_gateway.tracking import FakeLogisticsGateway
        from fakes.erp_builders import state
        from fakes.mcp_write_env import build_seed

        seed = build_seed(
            tmp_path / "erp_overpaid",
            delivered_on=delivered_on or (TestClock()().date() - timedelta(days=3)),
            paid_minor=paid_minor,
        )
        # The 06 Background says paid EUR 18,400.00 and the buyer asks EUR 2,400.00 back: the
        # order is worth (and invoiced) `paid - extra`, the payments total `paid` (M5.4e).
        due = paid_minor - extra
        orders = [json.loads(x) for x in (seed / "orders.jsonl").read_text().splitlines()]
        for row in orders:
            if row["so_no"] == SO:
                row["amount_total_minor"] = due
        (seed / "orders.jsonl").write_text("".join(json.dumps(r) + "\n" for r in orders))
        lines = [json.loads(x) for x in (seed / "order_lines.jsonl").read_text().splitlines()]
        for row in lines:  # the order total is the sum of its lines: fewer P-100 pieces
            if row["ref"] == "OL-1842-2":
                assert extra % row["price_unit_minor"] == 0, "whole P-100 pieces"
                row["qty"] -= extra // row["price_unit_minor"]
                row["subtotal_minor"] = row["qty"] * row["price_unit_minor"]
        (seed / "order_lines.jsonl").write_text("".join(json.dumps(r) + "\n" for r in lines))
        invoices = [json.loads(x) for x in (seed / "invoices.jsonl").read_text().splitlines()]
        for row in invoices:
            if row["ref"] == "INV-1842-C":
                row["amount_minor"] = due
        (seed / "invoices.jsonl").write_text("".join(json.dumps(r) + "\n" for r in invoices))
        logistics = FakeLogisticsGateway.from_seed_dir(seed)
        erp = FakeErpAdapter.from_seed_dir(seed, logistics)
        for _ in range(version - 1):
            erp.set_order_state(SO, state(picking="done"))
        return erp, logistics

    # --- fault hooks ------------------------------------------------------------------------
    def fail_after_erp_commit(self, method: str = "create_credit_note") -> None:
        """The ERP applies the next `method` write, then raises (the answer is lost): C3."""
        original = getattr(self.erp, method)

        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            setattr(self.erp, method, original)
            self.erp.fail_after_commit(Unavailable("erp timeout", retryable=True))
            try:
                return await original(*args, **kwargs)
            finally:
                self.fired = "after_erp_commit"

        setattr(self.erp, method, wrapper)

    def crash_before_call(self, tool: str, nth: int = 1) -> None:
        self.crash_before = (tool, nth)

    # --- the worker's `mcp_call_tool` ------------------------------------------------------
    async def __call__(self, name: str, arguments: dict[str, Any], *, meta: Any) -> Any:
        redacted = {k: ("<token>" if k == "approval_token" else v) for k, v in arguments.items()}
        call = McpCall(name, redacted, "approval_token" in arguments, dict(meta or {}))
        self.calls.append(call)
        if self.on_call is not None:
            await self.on_call(call)
        if self.crash_before is not None and self.crash_before[0] == name:
            tool, nth = self.crash_before
            if sum(1 for c in self.calls if c.name == tool) == nth:
                self.crash_before = None
                call.outcome = "worker_died_before_sending"
                raise WorkerDied(f"the worker died before sending {name}")
        queued = self.canned.get(name)
        if queued:
            canned = queued.pop(0)
            if canned is not None:
                self._note(call, canned)
                return canned
        async with Client(self.server, raise_exceptions=True) as client:
            result = await client.call_tool(name, arguments, meta=meta)
        self._note(call, result)
        if self.fired is not None:
            point, self.fired = self.fired, None
            raise WorkerDied(f"the worker died at {point}")
        if self.crash_after_ok and name in WRITE_TOOLS and not result.is_error:
            self.crash_after_ok = False
            raise WorkerDied("the worker died after commerce-mcp answered ok")
        return result

    @staticmethod
    def _note(call: McpCall, result: Any) -> None:
        body = result.structured_content or {}
        if result.is_error:
            error = body.get("error", {})
            call.outcome = str(error.get("type"))
            call.code = (error.get("details") or {}).get("code")
        else:
            call.outcome = "ok"
        call.result = body

    async def tool_schemas(self) -> dict[str, dict[str, Any]]:
        async with Client(self.server, raise_exceptions=True) as client:
            tools = (await client.list_tools()).tools
        return {t.name: {**dict(t.input_schema), "description": t.description} for t in tools}

    # --- reading ----------------------------------------------------------------------------
    @property
    def write_calls(self) -> list[McpCall]:
        return [c for c in self.calls if c.name in WRITE_TOOLS]

    async def credit_notes(self) -> list[dict[str, Any]]:
        return await self.wenv.credit_notes(SO)

    async def refunds(self) -> list[dict[str, Any]]:
        return [r for r in await self.wenv.refunds(SO) if r["kind"] != "credit_note"]

    async def version(self) -> str:
        return await self.wenv.version(SO)

    async def bump_version(self) -> str:
        """Another change of the order (another writer): the version moves, nothing else."""
        from fakes.erp_builders import state

        self.erp.set_order_state(SO, state(picking="done"))
        return await self.version()

    async def book_credit_note(self, amount: Money, *, key: str | None = None) -> str:
        """A separate credit note booked straight in the ERP (06 stale-state scenario)."""
        version = await self.version()
        result = await self.erp.create_credit_note(
            BUYER,
            SO,
            expected_version=version,
            amount=amount,
            reason="goodwill",
            idempotency_key=key or f"other-{uuid.uuid4().hex}",
        )
        return str(result.credit_note_id)

    # --- arranging the ERP state an approval was NOT given for ---------------------------------
    def set_fx(self, eur_to_usd: str) -> None:
        """1 EUR = `eur_to_usd` USD from now on (the order version does not move)."""
        from decimal import Decimal

        self.erp._fx["EUR"] = Decimal(1) / Decimal(eur_to_usd)  # type: ignore[attr-defined]

    def add_buyer_flag(self, flag: str) -> None:
        self.erp._buyers[BUYER].flags.append(flag)  # type: ignore[attr-defined]

    def lower_unit_price(self, price_unit_minor: int) -> None:
        """The ERP unit price of the order's line is now `price_unit_minor`: the affected-lines
        value (qty x ERP unit price, `agent.sop.facts`), hence the eligible amount, drops. The
        order version does not move (a direct change of the fake)."""
        order = self.erp._orders[SO]  # type: ignore[attr-defined]
        for line in order.lines:
            line.price_unit_minor = price_unit_minor

    def reject_claim(self) -> None:
        order = self.erp._orders[SO]  # type: ignore[attr-defined]
        order.claims[0] = order.claims[0].model_copy(update={"status": "rejected"})


# --- the checkpointer ------------------------------------------------------------------------
class CrashingSaver(AsyncPostgresSaver):
    """The worker's `AsyncPostgresSaver`; `arm(n)`: the n-th awaited checkpoint write (`aput`,
    the superstep's checkpoint) from now on raises `SimulatedCrash` once. The pending writes of
    a task are saved in the background in LangGraph 1.3.x (a failure surfaces only at the end of
    a run), so only `aput` stops the run at the superstep, as `test_sop_durable_pg` relies on."""

    armed_after: int | None = None
    failures: int = 0
    puts: int = 0

    def arm(self, nth: int = 1) -> None:
        self.armed_after, self.puts = nth, 0

    # M6 gate 1 (F4): `after_node[name]` is awaited ONCE, right after the checkpoint written when
    # node `name` finished (its effect is committed): the window between two nodes, e.g.
    # `send_gate` and `send_reply`. The hook may do anything (another run, an UPDATE, a barrier,
    # raise a `BaseException` to kill the "process" there).
    after_node: dict[str, Callable[[], Awaitable[None]]] | None = None

    async def aput(self, *args: Any, **kwargs: Any) -> Any:
        if self.armed_after is not None:
            self.puts += 1
            if self.puts >= self.armed_after:
                self.armed_after = None
                self.failures += 1
                raise SimulatedCrash("the worker died between a node's commit and its checkpoint")
        result = await super().aput(*args, **kwargs)
        hooks = self.after_node or {}
        checkpoint = args[1] if len(args) > 1 else kwargs.get("checkpoint", {})
        path = (checkpoint.get("channel_values") or {}).get("path") or []
        done = path[-1] if path else None  # the node whose superstep this checkpoint closes
        if done in hooks:
            await hooks.pop(done)()
        return result


@asynccontextmanager
async def open_crashing_saver() -> AsyncIterator[CrashingSaver]:
    conninfo = make_conninfo(worker_dsn(), options=f"-csearch_path={SCHEMA}")
    conn = await AsyncConnection[DictRow].connect(
        conninfo, autocommit=True, prepare_threshold=0, row_factory=dict_row
    )
    async with conn:
        yield CrashingSaver(conn)


# --- the worker -----------------------------------------------------------------------------
class AdvancingSleep(SleepRecorder):
    """`GraphDeps.sleep` that returns at once, records the delays and (optionally) moves the
    commerce-mcp clock by the time it was asked to wait, as real waiting would."""

    def __init__(self, clock: TestClock | None = None) -> None:
        super().__init__()
        self.clock = clock

    async def __call__(self, seconds: float) -> None:
        await super().__call__(seconds)
        if self.clock is not None:
            self.clock.advance(seconds)


def claim_model(
    *,
    qty: int,
    resolution: str = "unspecified",
    intent: str = "shortage_wrong_item",
    script: list[Any] | None = None,
) -> SopScriptModel:
    """The scripted model of a shortage claim of `qty` x P-100 (EUR 50.00 each): the reads a
    claims SOP needs, the buyer's statements as facts. The claim exists in the ERP (`claim_for`),
    so the SOP proposes ONE money action on it (no `create_claim`)."""
    return SopScriptModel(
        responses=[],
        classification=classification_for(intent),
        script=script if script is not None else claim_script(),
        extract_facts=buyer_facts(qty, resolution=resolution, claim_type="shortage"),
    )


@dataclass
class Worker:
    holder: str
    deps: Any
    pipeline: Any
    saver: CrashingSaver
    model: Any
    sleep: AdvancingSleep
    ctx: dict[str, Any] = field(default_factory=dict[str, Any])

    async def inbound(self, message_id: str | uuid.UUID) -> str:
        job = importlib.import_module("worker.main").process_inbound_message
        return str(await job(self.ctx, str(message_id)))

    async def resume(self, approval_id: str | uuid.UUID) -> str:
        job = importlib.import_module("worker.main").resume_approval
        return str(await job(self.ctx, str(approval_id)))


@dataclass
class Parked:
    ids: dict[str, Any]
    approval_id: uuid.UUID
    worker: Worker
    model: Any

    @property
    def ticket_id(self) -> uuid.UUID:
        return uuid.UUID(self.ids["ticket_id"])

    @property
    def message_id(self) -> uuid.UUID:
        return uuid.UUID(self.ids["message_id"])


class World:
    """One test's world; `await World.open(tmp_path, keys)` and `await world.close()`."""

    def __init__(
        self,
        tmp_path: Path,
        keys: SigningKeys,
        durable: DurableEnv,
        api: ApiEnv,
        mcp: McpWorld,
        *,
        own_api: bool = True,
    ) -> None:
        self.own_api = own_api
        self.tmp_path, self.keys = tmp_path, keys
        self.durable, self.api, self.mcp = durable, api, mcp
        self.resumes: ResumeRecorder = api.enqueuer
        self.stack = AsyncExitStack()
        self.people: dict[str, User] = {}
        self.tickets: list[uuid.UUID] = []
        self.messages: list[uuid.UUID] = []
        self.approvals: list[uuid.UUID] = []
        self.redis = RecordingRedis()
        # M5.4f: `GraphDeps.autonomy_for` of every worker this world builds (None: not set)
        self.autonomy_for: Callable[[str], str] | None = None
        # M6.1c: `GraphDeps.auto_execute_actions` of every worker (None: not set; empty default)
        self.agent_auto_execute: frozenset[str] | None = None

    @classmethod
    async def open(
        cls,
        tmp_path: Path,
        keys: SigningKeys,
        *,
        api: ApiEnv | None = None,
        autonomy_for: Callable[[str], str] | None = None,
        agent_auto_execute: Iterable[str] | None = None,
        **mcp_kw: Any,
    ) -> World:
        """`api`: share an existing API environment (the BDD scenarios build theirs first).
        `autonomy_for`: handed to `GraphDeps.autonomy_for` of the world's workers (M5.4f)."""
        durable = await DurableEnv.open(tmp_path)
        shared = api if api is not None else ApiEnv(keys, enqueuer=ResumeRecorder())
        mcp = McpWorld(tmp_path / "erp", keys, **mcp_kw)
        world = cls(tmp_path, keys, durable, shared, mcp, own_api=api is None)
        world.autonomy_for = autonomy_for
        world.agent_auto_execute = (
            None if agent_auto_execute is None else frozenset(agent_auto_execute)
        )
        return world

    async def close(self) -> None:
        owner = self.api.owner
        async with owner.begin() as c:
            for approval_id in self.approvals:
                await c.execute(
                    text("DELETE FROM app.approval_tokens WHERE approval_id = :i"),
                    {"i": approval_id},
                )
                await c.execute(
                    text(
                        "UPDATE app.approval_requests SET status = 'rejected', decided_at = now()"
                        " WHERE id = :i AND status = 'awaiting_approval'"
                    ),
                    {"i": approval_id},
                )
        await self.stack.aclose()
        if self.own_api:
            await self.api.close()
        await self.durable.close()

    # --- people -------------------------------------------------------------------------------
    async def person(self, name: str) -> User:
        if name not in self.people:
            self.people[name] = await self.api.user(ROLES[name])
        return self.people[name]

    # --- the worker -------------------------------------------------------------------------
    async def worker(
        self,
        holder: str = "W1",
        *,
        model: Any = None,
        clock: Callable[[], Any] = utcnow,
        advancing_sleep: bool = False,
        lease_seconds: float | None = None,
        schemas: dict[str, dict[str, Any]] | None = None,
        outbound: Any = None,
        wall_clock: Callable[[], Any] | None = None,
    ) -> Worker:
        """A worker process: its own checkpointer connection, deps and pipeline. A worker
        without a `model` must not call one (resumes add no model step: D-NOMODEL)."""
        saver = await self.stack.enter_async_context(open_crashing_saver())
        sleep = AdvancingSleep(self.mcp.clock if advancing_sleep else None)
        model = model if model is not None else HookedChatModel(responses=[])
        deps = make_sop_deps(
            self.durable,  # type: ignore[arg-type]  # only .store/.factory are read
            model=model,
            mcp_call_tool=self.mcp,
            schemas=schemas if schemas is not None else await self.mcp.tool_schemas(),
            factory=self.durable.factory,
            store=self.durable.store,
            clock=clock,
            sleep=sleep,
            autonomy_for=self.autonomy_for,
            auto_execute_actions=self.agent_auto_execute,
            outbound=outbound,  # M6.3: a probing outbound; None = the recording fake
            contacts=FakeContactLookup(contacts_for(self.durable.address)),
            # M6 gate round 2 (G1): the wall clock the rate window reads (a clock that steps back)
            deps_extra={"wall_clock": wall_clock} if wall_clock is not None else None,
        )
        build_pipeline = importlib.import_module("agent.pipeline").build_pipeline
        pipeline = build_pipeline(deps, checkpointer=saver)
        ctx: dict[str, Any] = {
            "session_factory": self.durable.factory,
            "pipeline": pipeline,
            "holder": holder,
            "redis": self.redis,
        }
        if lease_seconds is not None:
            ctx["lease_duration"] = timedelta(seconds=lease_seconds)
        return Worker(holder, deps, pipeline, saver, model, sleep, ctx)

    # --- arranging ---------------------------------------------------------------------------
    async def claim_mail(
        self,
        amount: str,
        *,
        resolution: str = "unspecified",
        in_reply_to: str | None = None,
        with_claim: bool = True,
        intent: str = "shortage_wrong_item",
        photos: int = 0,
        claim_type: str = "shortage",
    ) -> tuple[dict[str, Any], SopScriptModel]:
        """The ERP gets a shortage claim worth `amount` (so the SOP proposes ONE money action on
        it; `with_claim=False`: none, so the SOP proposes `create_claim` first); Anna Berg's
        verified mail arrives."""
        minor = eur(amount).amount_minor
        assert minor % UNIT_PRICE_MINOR == 0, "the claim is a whole number of EUR 50.00 pieces"
        if with_claim:
            await self.mcp.wenv.claim_for(SO, eur(amount), claim_type=claim_type)
        ids = await self.durable.deliver_mail(
            body=f"Hello,\n\nWe are short on PO {PO}: please credit the missing pieces.\n",
            in_reply_to=in_reply_to,
        )
        self.tickets.append(uuid.UUID(ids["ticket_id"]))
        self.messages.append(uuid.UUID(ids["message_id"]))
        if photos:  # a damage claim needs photo evidence from the ticket's attachments (M3.8)
            await add_photos(self.durable, ids["message_id"], damage_photos(photos))  # type: ignore[arg-type]
        return ids, claim_model(qty=minor // UNIT_PRICE_MINOR, resolution=resolution, intent=intent)

    async def park(
        self,
        amount: str = "1150.00",
        *,
        resolution: str = "unspecified",
        holder: str = "W1",
        worker: Worker | None = None,
        intent: str = "shortage_wrong_item",
        photos: int = 0,
        claim_type: str = "shortage",
    ) -> Parked:
        """Deliver a claim mail and run the inbound job: the run parks at `await_approval`."""
        ids, model = await self.claim_mail(
            amount,
            resolution=resolution,
            intent=intent,
            photos=photos,
            claim_type=claim_type,
        )
        w = worker or await self.worker(holder, model=model)
        got = await w.inbound(ids["message_id"])
        assert got == "parked", f"the inbound job returned {got!r}, expected 'parked'"
        approval_id = await self.the_request(ids["message_id"])
        return Parked(ids, approval_id, w, model)

    async def the_request(self, message_id: str | uuid.UUID, round_: int = 0) -> uuid.UUID:
        async with self.api.owner.connect() as c:
            row = (
                await c.execute(
                    text(
                        "SELECT id FROM app.approval_requests WHERE message_id = :m AND round = :r"
                    ),
                    {"m": uuid.UUID(str(message_id)), "r": round_},
                )
            ).one_or_none()
        assert row is not None, f"no approval request for message {message_id} round {round_}"
        if row[0] not in self.approvals:
            self.approvals.append(row[0])
        return uuid.UUID(str(row[0]))

    async def approve(self, approval_id: uuid.UUID, *who: str, revision: int = 1) -> Any:
        """The given users approve in order (each gives one key); returns the last response."""
        response: Any = None
        for name in who:
            response = await self.api.decide(
                await self.person(name), approval_id, "approve", revision=revision
            )
            assert response.status_code == 200, response.text
        return response

    async def resume(self, parked_or_id: Parked | uuid.UUID, *, holder: str = "W2") -> str:
        """A (new) worker process runs the resume job of the approval."""
        approval_id = parked_or_id.approval_id if isinstance(parked_or_id, Parked) else parked_or_id
        return await (await self.worker(holder)).resume(approval_id)

    async def restart_workers(self) -> None:
        """All worker processes are restarted: every saver connection is closed, nothing of the
        old deps, pipelines or models is reused (the next `worker()` builds new ones)."""
        old = self.stack.pop_all()
        await old.aclose()

    async def state_of(self, ticket_id: str, message_id: str) -> dict[str, Any]:
        """The values of the message's thread as the checkpointer holds them (own connection)."""
        graph_mod = importlib.import_module("agent.graph")
        async with open_crashing_saver() as saver:
            graph = graph_mod.build_graph(checkpointer=saver)
            snapshot = await graph.aget_state(
                {"configurable": {"thread_id": f"{ticket_id}:{message_id}"}}
            )
        return dict(snapshot.values or {})

    async def add_round(
        self, message_id: str | uuid.UUID, ticket_id: str | uuid.UUID, round_: int, spec: Any
    ) -> uuid.UUID:
        """A request row of a LATER round of the same message, as `request_approval` would write
        it (owner INSERT, `fakes.m54b_env` row shape)."""
        from fakes import m54a_pg as pg

        params = pg.request_params(
            uuid.UUID(str(ticket_id)),
            uuid.UUID(str(message_id)),
            round=round_,
            buyer_id=BUYER,
            actions=json.dumps(spec.actions),
            verdicts=json.dumps(spec.verdicts),
            policy_facts=json.dumps(spec.facts),
            approvers_required=spec.approvers,
            tier=spec.tier,
            assigned_to=f"pool:{spec.approvers[0]}",
        )
        async with self.api.owner.begin() as c:
            await c.execute(text(pg.INSERT_REQUEST), params)
        self.approvals.append(params["id"])
        return uuid.UUID(str(params["id"]))

    async def drain_resumes(self, *, holder: str = "W2") -> list[str]:
        """The queue consumer: every resume the API enqueued since the last call is run by a
        worker; returns the job results."""
        results: list[str] = []
        pending = list(self.resumes.resumes)
        self.resumes.resumes.clear()
        for approval_id in pending:
            results.append(await self.resume(approval_id, holder=holder))
        return results

    # --- reading -----------------------------------------------------------------------------
    async def row(self, approval_id: uuid.UUID) -> dict[str, Any]:
        return await self.api.row(approval_id)

    async def closures(self, approval_id: uuid.UUID) -> list[dict[str, Any]]:
        async with self.api.owner.connect() as c:
            rows = await c.execute(
                text(
                    "SELECT status, reason FROM app.approval_request_closures"
                    " WHERE approval_id = :i ORDER BY at"
                ),
                {"i": approval_id},
            )
            return [dict(r._mapping) for r in rows]

    async def effective_status(self, approval_id: uuid.UUID) -> str:
        async with self.api.owner.connect() as c:
            value = (
                await c.execute(
                    text("SELECT status FROM app.approval_status WHERE id = :i"),
                    {"i": approval_id},
                )
            ).scalar_one()
        return str(value)

    async def events(self, ticket_id: uuid.UUID | str, type_: str | None = None) -> list[Any]:
        return await self.durable.events(ticket_id, type_)

    async def event_types(self, ticket_id: uuid.UUID | str) -> list[str]:
        return [e.type for e in await self.durable.events(ticket_id)]

    async def requests_of(self, message_id: str | uuid.UUID) -> list[dict[str, Any]]:
        async with self.api.owner.connect() as c:
            rows = await c.execute(
                text("SELECT * FROM app.approval_requests WHERE message_id = :m ORDER BY round"),
                {"m": uuid.UUID(str(message_id))},
            )
            return [dict(r._mapping) for r in rows]

    async def interrupts_of(self, ticket_id: str, message_id: str) -> list[Any]:
        """The pending interrupts of the message's thread, read through a SEPARATE saver (a
        second connection, as another process would see them)."""
        graph_mod = importlib.import_module("agent.graph")
        async with open_crashing_saver() as saver:
            graph = graph_mod.build_graph(checkpointer=saver)
            snapshot = await graph.aget_state(
                {"configurable": {"thread_id": f"{ticket_id}:{message_id}"}}
            )
        return [i for task in snapshot.tasks for i in task.interrupts]

    async def tokens_of(self, approval_id: uuid.UUID) -> list[str]:
        return [str(r["token"]) for r in await self.api.tokens(approval_id)]

    async def erp_total_writes(self) -> int:
        return len(await self.mcp.credit_notes()) + len(await self.mcp.refunds())

    # --- secrets ---------------------------------------------------------------------------
    async def scan(self, secrets: Iterable[str], *, logs: Iterable[Any] = ()) -> list[str]:
        """Where do `secrets` (or any JWT-shaped string) occur? Every checkpoint table of the
        worker's threads (raw bytes), `graph_node_effects.update`, `ticket_events.payload`,
        `approval_requests`, `approval_decisions`, and the given log entries. Empty = clean."""
        needles = [s for s in secrets if s]
        hits: list[str] = []

        def look(where: str, blob: str) -> None:
            hits.extend(f"{where}: {n[:12]}..." for n in needles if n in blob)
            if JWT_SHAPE.search(blob):
                hits.append(f"{where}: JWT-shaped string")

        threads = [f"{t}:%" for t in self.tickets]
        async with self.durable.worker_engine.connect() as c:
            for thread in threads:
                for table, expr in (
                    ("checkpoints", "checkpoint::text || metadata::text"),
                    ("checkpoint_blobs", "encode(blob, 'escape')"),
                    ("checkpoint_writes", "encode(blob, 'escape') || channel || task_id"),
                ):
                    rows = await c.execute(
                        text(f"SELECT {expr} FROM {SCHEMA}.{table} WHERE thread_id LIKE :t"),
                        {"t": thread},
                    )
                    for (blob,) in rows:
                        look(f"{SCHEMA}.{table}", str(blob))
            await c.rollback()
        async with self.api.owner.connect() as c:
            for mid in self.messages:
                rows = await c.execute(
                    text('SELECT "update"::text FROM app.graph_node_effects WHERE message_id = :m'),
                    {"m": mid},
                )
                for (blob,) in rows:
                    look("graph_node_effects", str(blob))
            for tid in self.tickets:
                rows = await c.execute(
                    text("SELECT payload::text FROM app.ticket_events WHERE ticket_id = :t"),
                    {"t": tid},
                )
                for (blob,) in rows:
                    look("ticket_events", str(blob))
                rows = await c.execute(
                    text("SELECT t::text FROM app.approval_requests t WHERE ticket_id = :t"),
                    {"t": tid},
                )
                for (blob,) in rows:
                    look("approval_requests", str(blob))
            for aid in self.approvals:
                rows = await c.execute(
                    text("SELECT t::text FROM app.approval_decisions t WHERE approval_id = :i"),
                    {"i": aid},
                )
                for (blob,) in rows:
                    look("approval_decisions", str(blob))
            await c.rollback()
        for entry in logs:
            look("log", repr(entry))
        return hits


class RecordingRedis:
    """arq's `ctx["redis"]` as the jobs use it: `enqueue_job` and `delete`."""

    def __init__(self) -> None:
        self.enqueued: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.deleted: list[str] = []

    async def enqueue_job(self, function: str, *args: Any, **kwargs: Any) -> Any:
        self.enqueued.append((function, args, kwargs))
        return SimpleNamespace(job_id=kwargs.get("_job_id"))

    async def delete(self, *keys: str) -> int:
        self.deleted.extend(keys)
        return len(keys)


def flatten(value: Any) -> list[str]:
    """Every string inside a decoded checkpoint value (dict keys and values, lists, the `.value`
    and `.id` of an Interrupt)."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        out: list[str] = []
        for k, v in value.items():
            out += flatten(k) + flatten(v)
        return out
    if isinstance(value, (list, tuple, set, frozenset)):
        return [s for v in value for s in flatten(v)]
    if hasattr(value, "value") and hasattr(value, "id"):
        return flatten(value.value) + flatten(value.id)
    return []


async def checkpoint_write_values(
    world: World, ticket_id: str, message_id: str, channel: str
) -> list[Any]:
    """The decoded values of every `checkpoint_writes` row of the message's thread on `channel`
    (`__interrupt__`, `__resume__`)."""
    from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

    serde = JsonPlusSerializer()
    out: list[Any] = []
    async with world.durable.worker_engine.connect() as c:
        rows = await c.execute(
            text(
                f"SELECT type, blob FROM {SCHEMA}.checkpoint_writes"
                " WHERE thread_id = :t AND channel = :c"
            ),
            {"t": f"{ticket_id}:{message_id}", "c": channel},
        )
        for type_, blob in rows:
            out.append(serde.loads_typed((type_, bytes(blob))))
        await c.rollback()
    return out


def approved_amounts(row: Mapping[str, Any]) -> list[int | None]:
    return [(a["payload"].get("amount") or {}).get("amount_minor") for a in row["approved_actions"]]


def dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)


async def settle(seconds: float = 0.0) -> None:
    await asyncio.sleep(seconds)


__all__ = [
    "BUYER",
    "JWT_SHAPE",
    "PO",
    "RETRY_WAITS",
    "SO",
    "AdvancingSleep",
    "CrashingSaver",
    "HookedStore",
    "KeysSigner",
    "McpCall",
    "McpWorld",
    "Parked",
    "RecordingRedis",
    "SimulatedCrash",
    "Worker",
    "World",
    "approved_amounts",
    "checkpoint_write_values",
    "claim_model",
    "dumps",
    "flatten",
    "ok_write",
    "open_crashing_saver",
    "typed_error",
]
