# ruff: noqa: PT018
"""Test harness for the commerce-mcp WRITE tools (M2.3). Test-only.

`WriteEnv` builds a private ERP seed (the shared tests/fixtures/erp plus the data the 06/12
feature backgrounds need), the in-memory MCP store, a TestSigner keyset and the server, and
calls tools through the SDK's in-memory `Client`.

Seed arranged on top of tests/fixtures/erp (all of buyer B-10421, EUR):

* SO-2026-01842: DELIVERED (ACT EQUIPMENT GTOT laden at POD `delivered_on`), paid EUR 18,400.00
  (one commercial invoice, fully paid), refunded 0 (or `existing_credit_minor`), order version
  `version` (the fake bumps its integer version on every `set_order_state`; 1 + 6 = 7). Lines:
  SKU 37446 (mug) 100 x EUR 8.00 and SKU P-100 352 x EUR 50.00.
* SO-2026-01901: a second, independent order (paid EUR 5,000.00) for lock-independence tests.
* SO-2026-01950: IN_PRODUCTION, one line P-100 20 x EUR 50.00 = EUR 1,000.00.
* SO-2026-01960: PENDING_DEPOSIT, same line.
* FX: 1 EUR = 1.08 USD (units_per_usd 0.925925925925926).
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import json
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from mcp import Client

from common.errors import Unavailable
from common.money import Money
from fakes.approval_tokens import TestSigner
from fakes.erp_backends import copy_fixture_dir
from fakes.erp_builders import state

BUYER = "B-10421"
OTHER_BUYER = "B-20001"
TICKET = "HL-#100231"
SO = "SO-2026-01842"
SO_2 = "SO-2026-01901"
SO_PROD = "SO-2026-01950"
SO_PENDING = "SO-2026-01960"
FOREIGN_SO = "SO-2026-02001"  # B-20001's
FOREIGN_CONTACT = "C-20001-1"
BUYER_B = "B-20977"  # the second seeded buyer (opt-in: `WriteEnv(second_buyer=True)`)
CONTACT_B = "C-20977-1"
CONTACT_B_EMAIL = "lars.holm@kystbo.example"
SO_B = "SO-2026-02977"  # BUYER_B's own order
CONTACT = "C-10421-1"
MUG_SKU = "37446"
TABLE_SKU = "P-100"  # EUR 50.00 each on the seeded orders
EVIDENCE = ["s3://harborline-evidence/HL-100231/photo-1.jpg"]
ERROR_TYPES = {"NotFound", "Conflict", "PolicyRejected", "Unauthorized", "Unavailable"} | {
    "ValidationError"
}


_DEFAULT: Any = object()


def eur(amount: str | int) -> Money:
    """eur("1150.00") or eur(115000) (minor units)."""
    if isinstance(amount, int):
        return Money(amount_minor=amount, currency="EUR")
    whole, _, frac = amount.replace(",", "").partition(".")
    return Money(amount_minor=int(whole) * 100 + int((frac + "00")[:2]), currency="EUR")


def money_json(m: Money) -> dict[str, Any]:
    return {"amount_minor": m.amount_minor, "currency": m.currency}


async def maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


class TestClock:
    """Frozen at construction time (real UTC now) + an adjustable offset."""

    __test__ = False

    def __init__(self) -> None:
        self._base = datetime.now(UTC)
        self._offset = timedelta(0)

    def __call__(self) -> datetime:
        return self._base + self._offset

    def advance(self, seconds: float) -> None:
        self._offset += timedelta(seconds=seconds)


def _read(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _write(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def build_seed(
    dest: Path, *, delivered_on: date, paid_minor: int = 1_840_000, existing_credit_minor: int = 0
) -> Path:
    """Copy tests/fixtures/erp to `dest` and arrange the write-test data (see module doc)."""
    seed = copy_fixture_dir(dest)
    drop = "ord-1842"

    # fx: 1 EUR = 1.08 USD
    fx = _read(seed / "fx_rates.jsonl")
    for row in fx:
        if row["currency"] == "EUR":
            row["units_per_usd"] = "0.925925925925926"
    _write(seed / "fx_rates.jsonl", fx)

    contacts = _read(seed / "contacts.jsonl")
    contacts.append(
        {
            "ref": "C-10421-3",
            "buyer_ref": BUYER,
            "name": "Anna Berg",
            "email": "anna.berg@nordhavn.example",
            "verified": True,
        }
    )
    _write(seed / "contacts.jsonl", contacts)

    products = _read(seed / "products.jsonl")
    products.append(
        {
            "ref": "prod-mug",
            "sku": MUG_SKU,
            "name": "Ceramic mug 350ml",
            "list_price_usd_minor": 900,
            "moq": 100,
            "carton_qty": 24,
            "hs_code": "691110",
            "certifications": [],
            "category": "tableware",
        }
    )
    _write(seed / "products.jsonl", products)

    def order(ref: str, so_no: str, po: str, status: str, total: int) -> dict[str, Any]:
        return {
            "ref": ref,
            "so_no": so_no,
            "buyer_ref": BUYER,
            "po_no": po,
            "date_order": "2026-09-01T09:00:00Z",
            "currency": "EUR",
            "incoterm": "FOB",
            "payment_terms": "30/70 T/T",
            "status": status,
            "amount_total_minor": total,
        }

    orders = [o for o in _read(seed / "orders.jsonl") if o["ref"] != drop]
    orders.append(order("ord-1842", SO, "NH-4471", "DELIVERED", 1_840_000))
    orders.append(order("ord-1901", SO_2, "NH-4501", "DELIVERED", 500_000))
    orders.append(order("ord-1950", SO_PROD, "NH-4550", "IN_PRODUCTION", 100_000))
    orders.append(order("ord-1960", SO_PENDING, "NH-4560", "PENDING_DEPOSIT", 100_000))
    _write(seed / "orders.jsonl", orders)

    def line(ref: str, order_ref: str, product: str, qty: int, price: int) -> dict[str, Any]:
        return {
            "ref": ref,
            "order_ref": order_ref,
            "product_ref": product,
            "qty": qty,
            "price_unit_minor": price,
            "subtotal_minor": qty * price,
        }

    lines = [ln for ln in _read(seed / "order_lines.jsonl") if ln["order_ref"] != drop]
    lines += [
        line("OL-1842-1", "ord-1842", "prod-mug", 100, 800),
        line("OL-1842-2", "ord-1842", "prod-100", 352, 5000),
        line("OL-1901-1", "ord-1901", "prod-100", 100, 5000),
        line("OL-1950-1", "ord-1950", "prod-100", 20, 5000),
        line("OL-1960-1", "ord-1960", "prod-100", 20, 5000),
    ]
    _write(seed / "order_lines.jsonl", lines)

    def invoice(ref: str, order_ref: str, amount: int) -> dict[str, Any]:
        return {
            "ref": ref,
            "order_ref": order_ref,
            "kind": "commercial",
            "date": "2026-11-19T09:00:00Z",
            "currency": "EUR",
            "amount_minor": amount,
        }

    invoices = [i for i in _read(seed / "invoices.jsonl") if i["order_ref"] != drop]
    invoices += [
        invoice("INV-1842-C", "ord-1842", paid_minor),
        invoice("INV-1901-C", "ord-1901", 500_000),
    ]
    _write(seed / "invoices.jsonl", invoices)

    def payment(ref: str, invoice_ref: str, amount: int) -> dict[str, Any]:
        return {
            "ref": ref,
            "invoice_ref": invoice_ref,
            "date": "2026-11-25T09:00:00Z",
            "currency": "EUR",
            "amount_minor": amount,
            "anomaly": None,
        }

    payments = [
        p
        for p in _read(seed / "payments.jsonl")
        if p["invoice_ref"] not in {"INV-1842-D", "INV-1842-B"}
    ]
    payments += [
        payment("PAY-1842-C", "INV-1842-C", paid_minor),
        payment("PAY-1901-C", "INV-1901-C", 500_000),
    ]
    _write(seed / "payments.jsonl", payments)

    if existing_credit_minor:
        _write(
            seed / "credit_notes.jsonl",
            [
                {
                    "ref": "CN-1842-OLD",
                    "order_ref": "ord-1842",
                    "date": "2026-11-30T09:00:00Z",
                    "currency": "EUR",
                    "amount_minor": existing_credit_minor,
                    "reason": "earlier goodwill credit",
                    "source_invoice": "INV-1842-C",
                }
            ],
        )

    # SO_2 is delivered too (its claims need a delivery date for the claim windows)
    shipments = _read(seed / "shipments.jsonl")
    shipments.append(
        {
            "ref": "SHP-1901",
            "order_ref": "ord-1901",
            "bl_number": "HLBN26110901",
            "carrier_booking_ref": "BK-778901",
            "carrier": "Maersk",
            "mode": "SEA_FCL",
            "pol": "CNSHA",
            "pod": "DKAAR",
            "vessel": "MAERSK EDINBURGH",
            "voyage": "612E",
            "delayed": False,
        }
    )
    _write(seed / "shipments.jsonl", shipments)
    equipment = _read(seed / "equipment.jsonl")
    equipment.append(
        {
            "ref": "EQ-2",
            "shipment_ref": "SHP-1901",
            "container_number": "MSKU7654321",
            "iso_equipment_code": "22G1",
        }
    )
    _write(seed / "equipment.jsonl", equipment)

    events = _read(seed / "events.jsonl")
    events.append(
        {
            "ref": "EV-GTOT-1901",
            "shipment_ref": "SHP-1901",
            "event_type": "EQUIPMENT",
            "classifier": "ACT",
            "code": "GTOT",
            "event_datetime": f"{delivered_on.isoformat()}T12:00:00Z",
            "location": "DKAAR",
            "empty_indicator": "LADEN",
            "equipment_ref": "EQ-2",
        }
    )
    events.append(
        {
            "ref": "EV-GTOT",
            "shipment_ref": "SHP-1842",
            "event_type": "EQUIPMENT",
            "classifier": "ACT",
            "code": "GTOT",
            "event_datetime": f"{delivered_on.isoformat()}T12:00:00Z",
            "location": "DKAAR",
            "empty_indicator": "LADEN",
            "equipment_ref": "EQ-1",
        }
    )
    _write(seed / "events.jsonl", events)
    return seed


def add_second_buyer(seed: Path) -> Path:
    """Add buyer B-20977 (EUR) with its verified contact Lars Holm (C-20977-1) and one order of
    its own (SO-2026-02977, IN_PRODUCTION, one line) to a seed directory. Applied to the private
    copy only: tests/fixtures/erp stays as it is."""
    buyers = _read(seed / "buyers.jsonl")
    buyers.append(
        {
            "ref": BUYER_B,
            "name": "Kystbo Marine AS",
            "country": "NO",
            "currency": "EUR",
            "payment_terms": "30/70 T/T",
            "incoterm": "FOB",
            "flags": [],
            "lc_capable": False,
        }
    )
    _write(seed / "buyers.jsonl", buyers)
    contacts = _read(seed / "contacts.jsonl")
    contacts.append(
        {
            "ref": CONTACT_B,
            "buyer_ref": BUYER_B,
            "name": "Lars Holm",
            "email": CONTACT_B_EMAIL,
            "verified": True,
        }
    )
    _write(seed / "contacts.jsonl", contacts)
    orders = _read(seed / "orders.jsonl")
    orders.append(
        {
            "ref": "ord-2977",
            "so_no": SO_B,
            "buyer_ref": BUYER_B,
            "po_no": "KM-77",
            "date_order": "2026-10-05T09:00:00Z",
            "currency": "EUR",
            "incoterm": "FOB",
            "payment_terms": "30/70 T/T",
            "status": "IN_PRODUCTION",
            "amount_total_minor": 100_000,
        }
    )
    _write(seed / "orders.jsonl", orders)
    lines = _read(seed / "order_lines.jsonl")
    lines.append(
        {
            "ref": "OL-2977-1",
            "order_ref": "ord-2977",
            "product_ref": "prod-100",
            "qty": 20,
            "price_unit_minor": 5000,
            "subtotal_minor": 100_000,
        }
    )
    _write(seed / "order_lines.jsonl", lines)
    return seed


def fail_write(
    erp: Any, method: str, exc: Exception | None = None, *, after_commit: bool = False
) -> None:
    """Arm the fake so the NEXT `erp.<method>` call (a write) fails: before anything is applied
    (`fail_next`) or, with `after_commit`, after it was fully applied (ledger row included)
    and the caller sees `exc` ("committed but timed out"). One shot. The hooks are armed at
    the write itself, not up front, so the tool's gateway reads before it are unaffected."""
    error = exc or Unavailable("erp timeout", retryable=True)
    original = getattr(erp, method)

    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        setattr(erp, method, original)  # one shot
        (erp.fail_after_commit if after_commit else erp.fail_next)(error)
        return await original(*args, **kwargs)

    setattr(erp, method, wrapper)


class WriteEnv:
    """The write-tool server under test plus handles on the fake ERP, store and signer."""

    def __init__(
        self,
        tmp_path: Path,
        *,
        erp: Any = None,
        logistics: Any = None,
        store: Any = None,
        signer: TestSigner | None = None,
        clock: TestClock | None = None,
        erp_clock: Callable[[], datetime] | None = None,
        delivered_on: date | None = None,
        version: int = 7,
        existing_credit_minor: int = 0,
        paid_minor: int = 1_840_000,
        buyer: str = BUYER,
        auto_execute: Iterable[str] = (),
        second_buyer: bool = False,
        evidence: Any = None,
    ) -> None:
        """`auto_execute`: tool names for `Deps.auto_execute` (G9; default empty = the
        production default: every write needs an approval token). `buyer`: rename the seeded
        buyer B-10421 (fake ERP only) for runs against a shared Postgres mcp schema, whose
        30-day auto-approval audit must not leak between runs. `evidence` (M3.8): the photo
        evidence reader for `Deps.evidence` (a `commerce_mcp.evidence.PhotoEvidenceReader`);
        default: the Deps default, which counts 0 photos."""
        self.buyer = buyer
        self.evidence = evidence
        self.auto_execute = frozenset(auto_execute)
        self.clock = clock or TestClock()
        self.signer = signer or TestSigner()
        self.delivered_on = delivered_on or (self.clock().date() - timedelta(days=3))
        if erp is None:
            from erp_gateway.fake import FakeErpAdapter
            from erp_gateway.tracking import FakeLogisticsGateway

            seed_dir = build_seed(
                tmp_path / "erp_write",
                delivered_on=self.delivered_on,
                paid_minor=paid_minor,
                existing_credit_minor=existing_credit_minor,
            )
            if buyer != BUYER:
                for f in seed_dir.glob("*.jsonl"):
                    f.write_text(f.read_text(encoding="utf-8").replace(BUYER, buyer))
            if second_buyer:
                add_second_buyer(seed_dir)
            logistics = FakeLogisticsGateway.from_seed_dir(seed_dir)
            # M6.1 (coordinator ruling 2026-12-20): the fake ERP dates a created claim with an
            # optional injected clock (`FakeErpAdapter.from_seed_dir(..., clock=)`); the default is
            # unchanged, so the argument is passed only when a test injects one
            erp = (
                FakeErpAdapter.from_seed_dir(seed_dir, logistics, clock=erp_clock)
                if erp_clock is not None
                else FakeErpAdapter.from_seed_dir(seed_dir, logistics)
            )
            # the fake's order version is an integer starting at 1; each set_order_state bumps it
            for _ in range(version - 1):
                erp.set_order_state(SO, state(picking="done"))
        self.erp = erp
        self.logistics = logistics
        self._claims = 0
        self.store_mod = importlib.import_module("commerce_mcp.store")
        self.store = store if store is not None else self.store_mod.InMemoryMcpStore()
        self.server = self._build()

    def _build(self) -> Any:
        server_mod = importlib.import_module("commerce_mcp.server")
        policy_mod = importlib.import_module("policy")
        extra: dict[str, Any] = {"auto_execute": self.auto_execute} if self.auto_execute else {}
        if self.evidence is not None:
            extra["evidence"] = self.evidence
        return server_mod.build_server(
            server_mod.Deps(
                erp=self.erp,
                logistics=self.logistics,
                store=self.store,
                keys=self.signer.keyset(),
                policies=policy_mod.default_registry(),
                clock=self.clock,
                **extra,
            )
        )

    def restart_with_new_store(self) -> Any:
        """ "The mcp database was lost": same ERP, same keys, a brand-new empty store."""
        self.store = self.store_mod.InMemoryMcpStore()
        self.server = self._build()
        return self.store

    # --- calling --------------------------------------------------------------------------
    async def call(
        self,
        tool: str,
        args: dict[str, Any] | None = None,
        *,
        buyer: str | None = _DEFAULT,
        ticket: str | None = TICKET,
        sender_verified: bool | None = True,
        extra_meta: dict[str, Any] | None = None,
    ) -> Any:
        """`buyer=None` / `sender_verified=None` omit that `_meta` key (G14: the worker sets
        `_meta.sender_verified`; every test that is not about it sends True)."""
        meta: Any = {}
        if buyer is _DEFAULT:
            buyer = self.buyer
        if buyer is not None:
            meta["acting_buyer_id"] = buyer
        if ticket is not None:
            meta["ticket_id"] = ticket
        if sender_verified is not None:
            meta["sender_verified"] = sender_verified
        meta.update(extra_meta or {})
        async with Client(self.server, raise_exceptions=True) as client:
            return await client.call_tool(tool, args or {}, meta=meta)

    async def ok(self, tool: str, args: dict[str, Any] | None = None, **kw: Any) -> Any:
        result = await self.call(tool, args, **kw)
        assert not result.is_error, result.structured_content or result.content
        assert result.structured_content is not None
        return result.structured_content

    async def err(self, tool: str, args: dict[str, Any] | None = None, **kw: Any) -> dict[str, Any]:
        result = await self.call(tool, args, **kw)
        assert result.is_error, f"{tool} should fail, got {result.structured_content}"
        sc = result.structured_content
        assert isinstance(sc, dict) and set(sc) == {"error"}, sc
        error: dict[str, Any] = sc["error"]
        assert set(error) == {"type", "message", "retryable", "details"}, error
        assert error["type"] in ERROR_TYPES
        for block in result.content:
            text = getattr(block, "text", "")
            assert "Traceback" not in text and 'File "' not in text
        return error

    async def list_tools(self) -> dict[str, Any]:
        async with Client(self.server, raise_exceptions=True) as client:
            return {t.name: t for t in (await client.list_tools()).tools}

    # --- helpers --------------------------------------------------------------------------
    async def version(self, so_no: str = SO, buyer: str | None = None) -> str:
        return (await self.ok("get_order", {"ref": so_no}, buyer=buyer or self.buyer))["version"]

    async def credit_notes(self, so_no: str = SO) -> list[dict[str, Any]]:
        out = await self.ok("get_refund_history", {"so_no": so_no})
        return [r for r in out["refunds"] if r["kind"] == "credit_note"]

    async def refunds(self, so_no: str = SO) -> list[dict[str, Any]]:
        out = await self.ok("get_refund_history", {"so_no": so_no})
        return list(out["refunds"])

    # --- approval tokens ------------------------------------------------------------------
    def order_version(self, so_no: str = SO) -> str:
        """The fake's current order version (what an approver sees), without a tool call. Only
        for FakeErpAdapter; against Odoo pass `version=` (e.g. `run(env.version(so_no))`)."""
        orders: dict[str, Any] | None = getattr(self.erp, "_orders", None)
        assert orders is not None, "order_version needs the fake; pass version= explicitly"
        return str(orders[so_no].version)

    def contact_version(self, contact_id: str = CONTACT) -> str:
        """`commerce_mcp.writes.contact_version` of the contact as the fake holds it now."""
        contacts: dict[str, Any] = getattr(self.erp, "_contacts")  # noqa: B009
        writes = importlib.import_module("commerce_mcp.writes")
        return str(writes.contact_version(contacts[contact_id]))

    @staticmethod
    def money_hash_args(
        tool: str,
        so_no: str,
        amount: Money | None,
        *,
        reason_code: str = "goods_damaged",
        claim_id: str | None = None,
    ) -> dict[str, Any]:
        """The payload-hash arguments of issue_credit_note / issue_refund (all declared
        arguments except idempotency_key, approval_token, expected_version)."""
        args: dict[str, Any] = {
            "so_no": so_no,
            "amount": amount,
            "reason_code": reason_code,
            "claim_id": claim_id,
        }
        if tool == "issue_refund":
            args["method"] = "original_method"
        return args

    def payload_hash(self, tool: str, args: dict[str, Any], buyer: str | None = None) -> str:
        writes = importlib.import_module("commerce_mcp.writes")
        return str(writes.payload_hash(tool, buyer or self.buyer, args))

    def scope(
        self,
        tool: str,
        key: str,
        *,
        so_no: str = SO,
        amount: Money | None = None,
        ticket: str = TICKET,
        entity_type: str = "sale.order",
        entity_id: str | None = None,
        version: str | None = None,
        args: dict[str, Any] | None = None,
        claim_id: str | None = None,
        reason_code: str = "goods_damaged",
        buyer: str | None = None,
    ) -> Any:
        """The approval scope. `version` defaults to the entity's current version, `args` (the
        hashed arguments) to the credit/refund arguments built from `amount`/`claim_id`/
        `reason_code`; other tools must pass `args`."""
        tokens = importlib.import_module("commerce_mcp.tokens")
        entity = entity_id or so_no
        if version is None:
            version = (
                self.order_version(entity)
                if entity_type == "sale.order"
                else self.contact_version(entity)
            )
        if args is None:
            assert tool in {"issue_credit_note", "issue_refund"}, f"{tool}: pass args="
            args = self.money_hash_args(
                tool, so_no, amount, reason_code=reason_code, claim_id=claim_id
            )
        return tokens.ApprovalScope(
            action_type=tool,
            entity_type=entity_type,
            entity_id=entity,
            amount=amount,
            ticket_id=ticket,
            idempotency_key=key,
            version=version,
            payload_hash=self.payload_hash(tool, args, buyer or self.buyer),
        )

    def token(
        self,
        tool: str,
        key: str,
        *,
        so_no: str = SO,
        amount: Money | None = None,
        roles: Iterable[str] = ("supervisor",),
        approver_ids: tuple[str, ...] = ("sam",),
        jti: str | None = None,
        **scope_kw: Any,
    ) -> str:
        return self.signer.mint(
            self.scope(tool, key, so_no=so_no, amount=amount, **scope_kw),
            roles=list(roles),
            approver_ids=approver_ids,
            jti=jti,
            now=self.clock(),
        )

    async def credit_args(
        self,
        key: str,
        amount: Money,
        *,
        so_no: str = SO,
        version: str | None = None,
        token: str | None = None,
        claim_id: str | None = None,
        reason_code: str = "goods_damaged",
    ) -> dict[str, Any]:
        args: dict[str, Any] = {
            "so_no": so_no,
            "expected_version": version if version is not None else await self.version(so_no),
            "amount": money_json(amount),
            "reason_code": reason_code,
            "idempotency_key": key,
        }
        if token is not None:
            args["approval_token"] = token
        if claim_id is not None:
            args["claim_id"] = claim_id
        return args

    async def refund_args(
        self,
        key: str,
        amount: Money,
        *,
        so_no: str = SO,
        version: str | None = None,
        token: str | None = None,
        claim_id: str | None = None,
    ) -> dict[str, Any]:
        args = await self.credit_args(
            key, amount, so_no=so_no, version=version, token=token, claim_id=claim_id
        )
        args["method"] = "original_method"
        return args

    async def open_claim(
        self,
        key: str,
        *,
        sku: str = MUG_SKU,
        qty: int = 12,
        claim_type: str = "shortage",
        evidence: list[str] | None = None,
        so_no: str = SO,
    ) -> str:
        """create_claim (R1, no token); returns the claim_id. Default type `shortage` (the
        `evidence_uris` are never counted; photo evidence comes from `Deps.evidence`, M3.8, which
        counts 0 unless a test passes a reader to WriteEnv, so a `damage` claim is needs_info
        by default; the tests that are about damage pass claim_type="damage")."""
        out = await self.ok(
            "create_claim",
            {
                "so_no": so_no,
                "type": claim_type,
                "lines": [{"sku": sku, "qty_affected": qty}],
                "description": "Cartons arrived crushed",
                "evidence_uris": EVIDENCE if evidence is None else evidence,
                "idempotency_key": key,
            },
        )
        return str(out["claim_id"])

    async def deliver(self, so_no: str, *, days_ago: int = 3) -> None:
        """Make the order's delivery known to the claim windows: an ACT EQUIPMENT GTOT laden at
        the POD, `days_ago` days before the clock, in the logistics gateway (a fake on both ERP
        backends). For orders arranged through a backend (features/12), whose seed has no
        delivery event."""
        from fakes.erp_builders import milestone

        order = await self.erp.get_order(self.buyer, so_no)
        assert order.bl_no and order.pod, f"{so_no} has no shipment to deliver"
        at = self.clock() - timedelta(days=days_ago)
        await maybe_await(
            self.logistics.add_event(
                order.bl_no, milestone("EQUIPMENT", "ACT", "GTOT", order.pod, at, empty="LADEN")
            )
        )

    async def claim_for(
        self,
        so_no: str,
        value: Money,
        *,
        claim_type: str = "shortage",
        sku: str | None = None,
        evidence: bool = True,
        via_tool: bool = False,
    ) -> str:
        """Arrange the claim behind a credit/refund (a refund without `claim_id` is an
        overpayment refund, limited to the ERP's overpaid amount).

        Opens a claim whose ERP line value (qty x the order's unit price of `sku`, default the
        first order line that can carry `value`) is at least `value`, with photo evidence
        recorded in the store (which commerce-mcp does not count as photo evidence).
        Shipped claims_refunds verdict for it (type `shortage` by default: no photos needed):
        auto_approve up to USD 200 (EUR 185.18), supervisor up to USD 2,000, finance + supervisor
        above. Returns the claim_id.

        Default: straight on the fake ERP and the store, so the tool audit and the MCP idempotency
        rows stay untouched; the claim is dated within the claim window of the delivery
        (`delivered_on` + 3 days, never in the future). `via_tool`: through the `create_claim`
        tool (R1, no token; works on Odoo as well, where the claim is dated now)."""
        order = await self.erp.get_order(self.buyer, so_no)
        candidates = [
            ln
            for ln in order.lines
            if (sku is None or ln.sku == sku)
            and ln.qty * ln.unit_price.amount_minor >= value.amount_minor
        ]
        assert candidates, f"{so_no} has no line worth {value}"
        line = min(candidates, key=lambda ln: ln.unit_price.amount_minor)
        qty = -(-value.amount_minor // line.unit_price.amount_minor)  # ceil
        self._claims += 1
        key = f"claim-for-{so_no}-{self._claims}-{id(self)}"
        if via_tool:
            out = await self.ok(
                "create_claim",
                {
                    "so_no": so_no,
                    "type": claim_type,
                    "lines": [{"sku": line.sku, "qty_affected": qty}],
                    "description": "Cartons arrived crushed",
                    "evidence_uris": EVIDENCE if evidence else [],
                    "idempotency_key": key,
                },
            )
            return str(out["claim_id"])
        from erp_gateway.models import ClaimLineInput  # test-only, lazy like the other imports

        claim = await self.erp.create_claim(
            self.buyer,
            so_no,
            claim_type=claim_type,
            lines=[ClaimLineInput(sku=line.sku, qty_affected=qty)],
            description="Cartons arrived crushed",
            idempotency_key=key,
        )
        stored = self.erp._orders[so_no]  # fake only
        opened = min(
            self.clock(),
            datetime.combine(self.delivered_on + timedelta(days=3), datetime.min.time(), UTC),
        )
        stored.claims[:] = [
            c.model_copy(update={"opened_at": opened}) if c.claim_id == claim.claim_id else c
            for c in stored.claims
        ]
        if evidence:
            await maybe_await(self.store.record_claim_evidence(claim.claim_id, EVIDENCE))
        return str(claim.claim_id)

    # --- store inspection -----------------------------------------------------------------
    def audit(self) -> list[Any]:
        """Entries of the in-memory write_audit, oldest first. Assumption: the store exposes
        them as the attribute `audit` (a list of AuditEntry)."""
        entries = getattr(self.store, "audit", None)
        assert entries is not None, "InMemoryMcpStore must expose its audit entries as .audit"
        return list(entries)

    async def idem(self, key: str) -> Any:
        return await maybe_await(self.store.get_idempotency(key))


async def gather(*calls: Awaitable[Any]) -> list[Any]:
    return list(await asyncio.gather(*calls))


__all__: list[str] = [
    "BUYER",
    "CONTACT",
    "EVIDENCE",
    "FOREIGN_CONTACT",
    "FOREIGN_SO",
    "MUG_SKU",
    "OTHER_BUYER",
    "SO",
    "SO_2",
    "SO_PENDING",
    "SO_PROD",
    "TABLE_SKU",
    "TICKET",
    "TestClock",
    "WriteEnv",
    "eur",
    "fail_write",
    "gather",
    "maybe_await",
    "money_json",
]
