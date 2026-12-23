# ruff: noqa: PT018
"""M6.1c, worker side: `get_auto_approved_total` is a read tool called by CODE and never offered
to a model; its value, when it can be read, is the `auto_approved_last_30d` fact; any failure
keeps the fail-closed total.

Owner decision 3 (verbatim): "get_auto_approved_total as a read-only commerce-mcp tool, called by
code and never offered to a model: accepted." Ruling: "Until then it stays fail-closed."

Interface fixed for the implementer:
- `agent.tools.mcp_caller.CODE_ONLY_READ_TOOLS: frozenset[str] == {"get_auto_approved_total"}`,
  a subset of `READ_ONLY_TOOLS` (the caller may send it); it is NOT in
  `policy.sops.registry.READ_TOOLS` (the vocabulary of what a model may be offered, so a registry
  that names it in `read_tools` is refused by the loader), never in `allowed_tools(...)` and never
  in `offered_tools(...)`, even for a spec that names it;
- `agent.sop.auto_total.read_auto_approved_total(deps, state, currency) -> Money | None`: one
  code-built read `get_auto_approved_total {"currency": currency}` through `McpToolCaller`
  (`agent.sop.code_reads.read_tool`); the Money of `total` when the answer is
  `{"total": {"amount_minor": int >= 0, "currency": <the one asked>}, "window_days": 30}`, else
  None (no raise) for: a run without a verified acting buyer (no call at all), a tool absent from
  the tool schemas, a typed error, an exception or timeout, a wrong shape or type, a negative or
  non-int amount, another currency, another window;
- `agent.sop.facts.policy_facts(..., auto_approved_total: Money | None = None)`: for the claims
  and overpayment facts `auto_approved_last_30d` is that Money when it is in the order's
  currency and not negative; None (or anything else) keeps `fail_closed_auto_total`.
"""

from __future__ import annotations

import importlib
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
import yaml
from hypothesis import given, settings
from hypothesis import strategies as st
from mcp.types import CallToolResult, TextContent

from common.money import Money
from policy import default_registry
from policy.facts import ClaimsRefundsFacts
from policy.sops.intent_map import load_intent_map

TOOL = "get_auto_approved_total"
TODAY = date(2026, 12, 16)
SOP_IDS = sorted(route.sop_id for route in load_intent_map().values())
SCHEMA = {
    "type": "object",
    "properties": {"currency": {"type": "string"}},
    "description": "the buyer's auto-approved total",
}


def mod(name: str) -> Any:
    return importlib.import_module(name)


def state(*, verified: bool = True) -> dict[str, Any]:
    sender: dict[str, Any] = {"verified": verified, "buyer_id": "B-10421" if verified else None}
    return {"ticket_id": "T-1", "message_id": "M-1", "sender": sender}


def ok(total: Any, window: Any = 30) -> CallToolResult:
    return CallToolResult(
        content=[], structured_content={"total": total, "window_days": window}, is_error=False
    )


def money_json(amount: Any, currency: str = "EUR") -> dict[str, Any]:
    return {"amount_minor": amount, "currency": currency}


class Stub:
    def __init__(self, answer: Any = None, *, raises: BaseException | None = None) -> None:
        self.answer, self.raises = answer, raises
        self.calls: list[tuple[str, dict[str, Any], Any]] = []

    async def __call__(self, name: str, arguments: dict[str, Any], *, meta: Any) -> Any:
        self.calls.append((name, arguments, meta))
        if self.raises is not None:
            raise self.raises
        return self.answer


def deps(stub: Any, *, schemas: dict[str, Any] | None = None) -> Any:
    from agent.deps import GraphDeps
    from common.time import BusinessCalendar

    return GraphDeps(
        object_store=None,  # type: ignore[arg-type]
        models=None,  # type: ignore[arg-type]
        outbound=None,  # type: ignore[arg-type]
        clock=lambda: datetime(2026, 12, 16, 12, tzinfo=UTC),
        contacts=None,  # type: ignore[arg-type]
        authserv_id="mx.example",
        calendar=BusinessCalendar(),
        session_factory=None,  # type: ignore[arg-type]
        mcp_call_tool=stub,
        mcp_tool_schemas={TOOL: SCHEMA} if schemas is None else schemas,
    )


async def read(stub: Any, *, schemas: dict[str, Any] | None = None, verified: bool = True) -> Any:
    reader = mod("agent.sop.auto_total").read_auto_approved_total
    return await reader(deps(stub, schemas=schemas), state(verified=verified), "EUR")


# --- never offered to a model ------------------------------------------------------------------
def test_the_tool_is_code_only_and_a_caller_read_tool() -> None:
    caller = mod("agent.tools.mcp_caller")
    # M6.2a adds the code-only read of the look-alike check's known contact domains
    assert (
        frozenset({TOOL, "get_known_contact_domains", "get_reference_scope"})
        == caller.CODE_ONLY_READ_TOOLS
    )
    assert caller.CODE_ONLY_READ_TOOLS <= caller.READ_ONLY_TOOLS
    assert TOOL not in mod("policy.sops.registry").READ_TOOLS
    assert TOOL not in mod("policy.sops.registry").WRITE_TOOLS


@pytest.mark.parametrize("sop_id", SOP_IDS)
@pytest.mark.parametrize("verified", [True, False])
def test_no_sop_names_it_and_no_run_is_allowed_or_offered_it(sop_id: str, verified: bool) -> None:
    spec = mod("policy.sops.registry").default_sop_registry().get(sop_id)
    assert TOOL not in spec.read_tools and TOOL not in spec.actions
    assert TOOL not in mod("agent.sop.allowlist").allowed_tools(spec, sender_verified=verified)
    schemas = {TOOL: SCHEMA, **{t: {"type": "object"} for t in spec.read_tools}}
    offered = mod("agent.sop.gather").offered_tools(spec, state(verified=verified), schemas)
    assert TOOL not in offered


def test_even_a_spec_that_names_it_is_not_allowed_or_offered_it() -> None:
    spec = mod("policy.sops.registry").default_sop_registry().get("SOP-CLM-01")
    named = spec.model_copy(update={"read_tools": (*spec.read_tools, TOOL)})
    for verified in (True, False):
        assert TOOL not in mod("agent.sop.allowlist").allowed_tools(named, sender_verified=verified)
        schemas = {TOOL: SCHEMA, **{t: {"type": "object"} for t in named.read_tools}}
        assert TOOL not in mod("agent.sop.gather").offered_tools(
            named, state(verified=verified), schemas
        )


def test_a_registry_that_names_it_is_refused(tmp_path: Any) -> None:
    registry = mod("policy.sops.registry")
    data = yaml.safe_load(registry.REGISTRY_FILE.read_text(encoding="utf-8"))
    data["sops"]["SOP-ORD-01"]["read_tools"].append(TOOL)
    path = tmp_path / "registry.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    with pytest.raises(mod("policy.errors").PolicyError, match="non-read tool"):
        registry.load_sop_registry(path)


def test_the_gather_prompts_and_tool_definitions_never_mention_it() -> None:
    from pathlib import Path

    root = Path(mod("agent").__file__).resolve().parent
    for path in (root / "prompts").glob("*.md"):
        assert TOOL not in path.read_text("utf-8"), path.name
    assert TOOL not in (root / "sop" / "gather.py").read_text("utf-8")


# --- the reader ---------------------------------------------------------------------------------
async def test_a_good_answer_gives_the_money_and_the_call_is_exactly_one_read() -> None:
    stub = Stub(ok(money_json(12_300)))
    assert await read(stub) == Money(amount_minor=12_300, currency="EUR")
    assert len(stub.calls) == 1
    name, arguments, meta = stub.calls[0]
    assert name == TOOL and arguments == {"currency": "EUR"}
    assert meta["acting_buyer_id"] == "B-10421"


async def test_zero_is_a_real_total() -> None:
    assert await read(Stub(ok(money_json(0)))) == Money(amount_minor=0, currency="EUR")


async def test_an_unverified_run_makes_no_call_and_gets_none() -> None:
    stub = Stub(ok(money_json(0)))
    assert await read(stub, verified=False) is None
    assert stub.calls == []


async def test_a_tool_the_server_does_not_have_gets_none_and_no_call() -> None:
    stub = Stub(ok(money_json(0)))
    assert await read(stub, schemas={"get_order": {"type": "object"}}) is None
    assert stub.calls == []


@pytest.mark.parametrize(
    "answer",
    [
        CallToolResult(
            content=[TextContent(type="text", text="down")],
            structured_content={
                "error": {"type": "Unavailable", "message": "x", "retryable": True, "details": {}}
            },
            is_error=True,
        ),
        CallToolResult(
            content=[],
            structured_content={
                "error": {"type": "NotFound", "message": "x", "retryable": False, "details": {}}
            },
            is_error=True,
        ),
        CallToolResult(content=[], structured_content=None, is_error=False),
        CallToolResult(content=[], structured_content={}, is_error=False),
        ok(None),
        ok("0"),
        ok(money_json("0")),
        ok(money_json(1.5)),
        ok(money_json(True)),
        ok(money_json(-1)),
        ok(money_json(100, "USD")),  # asked for EUR
        ok(money_json(100), window=7),
        ok(money_json(100), window="30"),
        ok({"amount_minor": 100}),
        ok({"currency": "EUR"}),
        CallToolResult(content=[], structured_content={"window_days": 30}, is_error=False),
    ],
)
async def test_any_bad_answer_gives_none(answer: Any) -> None:
    assert await read(Stub(answer)) is None


@pytest.mark.parametrize(
    "boom", [TimeoutError(), ConnectionError("x"), RuntimeError("x"), ValueError("x")]
)
async def test_an_exception_gives_none(boom: BaseException) -> None:
    assert await read(Stub(raises=boom)) is None


@settings(max_examples=60, deadline=None)
@given(amount=st.integers(min_value=0, max_value=10**12))
async def test_any_non_negative_int_total_is_returned_as_it_is(amount: int) -> None:
    assert await read(Stub(ok(money_json(amount)))) == Money(amount_minor=amount, currency="EUR")


# --- the fact -----------------------------------------------------------------------------------
def claims_facts(total: Any = None) -> Any:
    from test_sop_facts_claims import DAMAGE, buyer, tool  # the claims facts kit of M5.2b

    return mod("agent.sop.facts").policy_facts(
        DAMAGE,
        tool(),
        buyer([{"sku": "A", "qty_affected": 1}]),
        sender_verified=True,
        evidence_photos_count=2,
        reported_on=TODAY,
        **({} if total is None else {"auto_approved_total": total}),
    )


def eur(minor: int) -> Money:
    return Money(amount_minor=minor, currency="EUR")


def test_a_read_total_is_the_fact_and_the_verdict_can_be_auto_approve() -> None:
    got = claims_facts(eur(0))
    assert got["auto_approved_last_30d"] == eur(0)
    v = default_registry().evaluate("claims_refunds", ClaimsRefundsFacts.model_validate(got))
    assert v.decision == "auto_approve" and "CLM-AUTO-BAND-USD200" in v.rule_ids


def test_a_total_over_the_cap_is_not_auto_approve() -> None:
    got = claims_facts(eur(1_000_000))
    assert got["auto_approved_last_30d"] == eur(1_000_000)
    v = default_registry().evaluate("claims_refunds", ClaimsRefundsFacts.model_validate(got))
    assert v.decision != "auto_approve"


def test_no_total_keeps_the_fail_closed_fact() -> None:
    got = claims_facts()
    cap = got["auto_approved_last_30d"]
    assert cap == mod("agent.sop.facts").fail_closed_auto_total("EUR", got["fx_to_usd"])
    assert claims_facts(None) == got


@pytest.mark.parametrize(
    "bad",
    [
        Money(amount_minor=0, currency="USD"),
        Money(amount_minor=-1, currency="EUR"),
        0,
        "0",
        {"amount_minor": 0, "currency": "EUR"},
    ],
)
def test_a_total_that_cannot_be_trusted_keeps_the_fail_closed_fact(bad: Any) -> None:
    try:
        got = claims_facts(bad)
    except ValueError:  # Money(-1) may refuse to build: then the test input is moot
        return
    closed = claims_facts()
    assert got["auto_approved_last_30d"] == closed["auto_approved_last_30d"]


@settings(max_examples=40, deadline=None)
@given(
    amount=st.integers(min_value=0, max_value=10**9), rate=st.integers(min_value=50, max_value=500)
)
def test_the_fact_is_always_the_given_total_or_the_fail_closed_one(amount: int, rate: int) -> None:
    from test_sop_facts_claims import DAMAGE, buyer, tool

    t = tool(rate=str(Decimal(rate) / 100))
    got = mod("agent.sop.facts").policy_facts(
        DAMAGE,
        t,
        buyer([{"sku": "A", "qty_affected": 1}]),
        sender_verified=True,
        evidence_photos_count=2,
        reported_on=TODAY,
        auto_approved_total=eur(amount),
    )
    assert got is not None and got["auto_approved_last_30d"] == eur(amount)
