"""Helpers for features/13_write_tool_approvals.feature (M2 gate). Test-only.

Fixture orders live in tests/fixtures/erp/approvals13/*.jsonl (an overlay: the shared
tests/fixtures/erp files are counted by other tests, so they stay untouched). `make_env` builds
the WriteEnv seed (tests/fakes/mcp_write_env.build_seed) and appends the overlay:

    SO-2026-01901 PENDING_DEPOSIT, EUR 1,000.00     SO-2026-01904 IN_PRODUCTION, 20725 x 480 @ 2.57
    SO-2026-01902 IN_PRODUCTION, EUR 10,000.00,     SO-2026-01905 READY_TO_SHIP, 20725 x 100 @ 2.57
                  deposit EUR 3,000.00 paid         SO-2026-01906 DELIVERED, 85038 x 1008 @ 4.10,
    SO-2026-01903 SHIPPED (ACT DEPA at the POL)                   issued BL_COPY, no COO
    buyer B-20977 with contact ops@other-buyer.example

`build_seed` already defines a second order SO-2026-01901 (ref ord-1901, DELIVERED, EUR 5,000.00
paid) for the lock-independence tests of M2.3. The feature needs a PENDING_DEPOSIT one under the
same number, so `make_env` drops build_seed's ord-1901 rows and uses the overlay's ord-1901-pd.
Nothing else is touched; the M2.3 tests keep their own seed.

Version labels: the Fake's order version is an integer (as a string) that starts at 1 and is
bumped by every `set_order_state`. The feature's label "vN" is the Fake's version "N";
`arrange_order` bumps (same state) until it is reached. A version can not go down.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from mcp import Client

from erp_gateway.status import ErpOrderState
from fakes.erp_backends import ERP_FIXTURE_DIR
from fakes.erp_builders import state
from fakes.mcp_write_env import ERROR_TYPES, TICKET, TestClock, WriteEnv, build_seed

OVERLAY_DIR = ERP_FIXTURE_DIR / "approvals13"
BUYER_PD_ORDER = "SO-2026-01901"
_DROPPED_ORDER_REF = "ord-1901"  # build_seed's DELIVERED second order (same so_no)
_DROPPED_INVOICE_REF = "INV-1901-C"
REASON = {"cancel_order": "changed", "create_rma": "damaged"}


def version_number(label: str) -> int:
    """The feature's "v7" is the Fake's order version 7."""
    assert label.startswith("v"), f"not a version label: {label!r}"
    assert label[1:].isdigit(), f"not a version label: {label!r}"
    return int(label[1:])


def version_label(n: int) -> str:
    return f"v{n}"


def _read(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _write(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def seed_dir(dest: Path, delivered_on: date) -> Path:
    seed = build_seed(dest, delivered_on=delivered_on)
    dropped = {
        "orders": ("ref", {_DROPPED_ORDER_REF}),
        "order_lines": ("order_ref", {_DROPPED_ORDER_REF}),
        "invoices": ("ref", {_DROPPED_INVOICE_REF}),
        "payments": ("invoice_ref", {_DROPPED_INVOICE_REF}),
    }
    for overlay in sorted(OVERLAY_DIR.glob("*.jsonl")):
        rows = _read(seed / overlay.name)
        if overlay.name[:-6] in dropped:
            key, values = dropped[overlay.name[:-6]]
            rows = [r for r in rows if r[key] not in values]
        _write(seed / overlay.name, rows + _read(overlay))
    return seed


def make_env(tmp_path: Path, *, delivered_on: date | None = None) -> WriteEnv:
    from erp_gateway.fake import FakeErpAdapter
    from erp_gateway.tracking import FakeLogisticsGateway

    clock = TestClock()
    on = delivered_on or clock().date() - timedelta(days=3)
    seed = seed_dir(tmp_path / "erp_approvals13", on)
    logistics = FakeLogisticsGateway.from_seed_dir(seed)
    erp = FakeErpAdapter.from_seed_dir(seed, logistics)
    return WriteEnv(tmp_path, erp=erp, logistics=logistics, clock=clock, delivered_on=on)


# --- order arrangement -----------------------------------------------------------------------
def _state_for(status: str, current: ErpOrderState) -> ErpOrderState:
    if status == "PENDING_DEPOSIT":
        return state(deposit_paid=False, picking="confirmed")
    if status == "IN_PRODUCTION":
        return state(deposit_paid=True, picking="confirmed")
    if status == "READY_TO_SHIP":
        return state(deposit_paid=True, picking="assigned")
    if status in {"SHIPPED", "DELIVERED"}:
        return state(deposit_paid=True, picking="done")
    raise AssertionError(f"no state arranged for {status}")


async def arrange_order(env: WriteEnv, so_no: str, status: str, version: int | None) -> None:
    """Bring a fixture order to `status` (if it is not there) and to integer version `version`."""
    erp: Any = env.erp
    order = erp._orders[so_no]
    current = (await erp.get_order(env.buyer, so_no)).status
    if current != status:
        erp.set_order_state(so_no, _state_for(status, order.state))
    if version is not None:
        assert order.version <= version, f"{so_no} is already past version {version}"
        while order.version < version:
            erp.set_order_state(so_no, order.state)
    assert (await erp.get_order(env.buyer, so_no)).status == status


def move_order(env: WriteEnv, so_no: str, status: str, version: int) -> None:
    """The order moved on: new state, exactly one version bump."""
    erp: Any = env.erp
    order = erp._orders[so_no]
    assert order.version == version - 1, f"{so_no} is at {order.version}, not {version - 1}"
    erp.set_order_state(so_no, _state_for(status, order.state))


# --- payload hash arguments (what `ph` binds) -----------------------------------------------
def hash_args(tool: str, call: dict[str, Any]) -> dict[str, Any]:
    """Every declared argument of the call except expected_version / idempotency_key /
    approval_token; absent optional ones as None; nested models with all their fields."""
    declared = {
        "request_order_change": ["so_no", "changes", "ship_to"],
        "cancel_order": ["so_no", "reason_code"],
        "create_rma": ["so_no", "lines", "reason_code"],
        "update_contact": ["contact_id", "fields"],
    }
    out = {name: call.get(name) for name in declared[tool]}
    if tool == "update_contact":
        out["fields"] = {"name": None, "phone": None, "role": None, **(out["fields"] or {})}
    if tool == "request_order_change" and out["ship_to"] is not None:
        out["ship_to"] = {
            "line2": None,
            "postal_code": None,
            "region": None,
            **out["ship_to"],
        }
    return out


# --- calling ---------------------------------------------------------------------------------
def with_auto_execute(env: WriteEnv, tools: Iterable[str]) -> None:
    """Rebuild the env's server with `Deps.auto_execute = frozenset(tools)` (assumption: Deps
    gains that field, M2 gate G9; the other Deps fields are those of WriteEnv._build)."""
    import importlib

    server_mod = importlib.import_module("commerce_mcp.server")
    policy_mod = importlib.import_module("policy")
    env.server = server_mod.build_server(
        server_mod.Deps(
            erp=env.erp,
            logistics=env.logistics,
            store=env.store,
            keys=env.signer.keyset(),
            policies=policy_mod.default_registry(),
            clock=env.clock,
            auto_execute=frozenset(tools),
        )
    )


async def call_tool(
    env: WriteEnv,
    tool: str,
    args: dict[str, Any],
    *,
    buyer: str | None = None,
    meta_extra: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """(result, error): exactly one is not None. Like WriteEnv.call/err, plus extra `_meta`."""
    meta: Any = {
        "acting_buyer_id": buyer or env.buyer,
        "ticket_id": TICKET,
        "sender_verified": True,
        **(meta_extra or {}),
    }
    async with Client(env.server, raise_exceptions=True) as client:
        result = await client.call_tool(tool, args, meta=meta)
    sc = result.structured_content
    if not result.is_error:
        assert sc is not None, result.content
        return sc, None
    assert isinstance(sc, dict), sc
    assert set(sc) == {"error"}, sc
    error: dict[str, Any] = sc["error"]
    assert set(error) == {"type", "message", "retryable", "details"}, error
    assert error["type"] in ERROR_TYPES
    return None, error


__all__ = [
    "BUYER_PD_ORDER",
    "REASON",
    "arrange_order",
    "call_tool",
    "hash_args",
    "make_env",
    "move_order",
    "seed_dir",
    "version_label",
    "version_number",
    "with_auto_execute",
]
