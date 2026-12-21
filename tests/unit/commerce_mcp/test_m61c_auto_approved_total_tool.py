# ruff: noqa: PT018
"""M6.1c: the read tool `get_auto_approved_total` of commerce-mcp.

Owner decision 3 (verbatim): "get_auto_approved_total as a read-only commerce-mcp tool, called by
code and never offered to a model: accepted."
Ruling: "auto_approved_last_30d ... computed by code from the system's own records of
automatically executed money actions for the buyer in the last 30 days, never from a model and
never from the message."

Interface fixed for the implementer (contracts/mcp-tools.md gets a row):
- `get_auto_approved_total(currency?)`: tier R0, buyer-scoped like the other buyer tools (the
  buyer is `_meta.acting_buyer_id`; there is NO buyer argument; a missing buyer is
  `Unauthorized`); `currency` (ISO-4217) defaults to the buyer's profile currency;
- output exactly `{"total": {"amount_minor": int, "currency": str}, "window_days": 30}`: the sum
  of `store.auto_approved_total(buyer, now - 30 days)` (the records commerce-mcp enforces its own
  cap with, `writes._auto_approved_30d`), in `currency`, other currencies converted at the ERP's
  rate of the day exactly as the server's own check does;
- a store or FX failure is the typed error `Unavailable`; the tool writes nothing.
"""

from __future__ import annotations

import importlib
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from common.errors import Unavailable
from fakes.mcp_write_env import BUYER, BUYER_B, SO, WriteEnv, eur

TOOL = "get_auto_approved_total"
REPO = Path(__file__).resolve().parents[3]
DAY = 86_400


@pytest.fixture
def env(tmp_path: Path) -> WriteEnv:
    return WriteEnv(tmp_path, auto_execute={"issue_credit_note"}, second_buyer=True)


async def auto_credit(env: WriteEnv, key: str = "K-auto", amount: str = "96.00") -> None:
    claim = await env.claim_for(SO, eur(amount))
    out = await env.ok("issue_credit_note", await env.credit_args(key, eur(amount), claim_id=claim))
    assert out["amount"]["amount_minor"] == eur(amount).amount_minor


async def total(env: WriteEnv, args: dict[str, Any] | None = None, **kw: Any) -> dict[str, Any]:
    got = await env.ok(TOOL, args or {}, **kw)
    assert set(got) == {"total", "window_days"}
    assert set(got["total"]) == {"amount_minor", "currency"}
    assert got["window_days"] == 30
    return got


# --- registration ------------------------------------------------------------------------------
async def test_the_tool_is_listed_read_only_and_the_server_has_twenty_two_tools(
    env: WriteEnv,
) -> None:
    tools = await env.list_tools()
    assert TOOL in tools and len(tools) == 22  # 21 + get_known_contact_domains (M6.2a)
    assert tools[TOOL].annotations is not None and tools[TOOL].annotations.read_only_hint is True
    schema = tools[TOOL].input_schema
    assert set(schema.get("properties", {})) == {"currency"}  # no buyer argument
    assert not schema.get("required")


def test_the_startup_allow_list_names_it_and_it_is_not_a_write_tool() -> None:
    server = importlib.import_module("commerce_mcp.server")
    assert TOOL in server.ALLOWED_TOOLS and TOOL not in server.FORBIDDEN_TOOLS
    server.check_tool_names([TOOL])  # does not raise
    assert TOOL not in importlib.import_module("policy.sops.registry").WRITE_TOOLS


def test_the_contract_lists_it_as_a_read_tool() -> None:
    text = (REPO / "specs/001-support-agent/contracts/mcp-tools.md").read_text("utf-8")
    rows = [ln for ln in text.splitlines() if ln.startswith(f"| `{TOOL}` |")]
    assert len(rows) == 1
    assert "currency" in rows[0] and "total" in rows[0]


# --- the value ---------------------------------------------------------------------------------
async def test_a_buyer_with_no_auto_approvals_has_a_zero_total_in_the_profile_currency(
    env: WriteEnv,
) -> None:
    assert (await total(env))["total"] == {"amount_minor": 0, "currency": "EUR"}


async def test_the_total_is_what_the_store_holds_for_the_buyer_and_the_window(
    env: WriteEnv,
) -> None:
    await auto_credit(env)
    got = await total(env)
    assert got["total"] == {"amount_minor": 9_600, "currency": "EUR"}
    held = await env.store.auto_approved_total(BUYER, env.clock() - timedelta(days=30))
    assert sum(m.amount_minor for m in held) == got["total"]["amount_minor"]
    assert {m.currency for m in held} == {"EUR"}


async def test_another_currency_is_converted_at_the_servers_own_rate(env: WriteEnv) -> None:
    await auto_credit(env)
    got = await total(env, {"currency": "USD"})
    assert got["total"] == {"amount_minor": 10_368, "currency": "USD"}  # EUR 96.00 x 1.08


async def test_it_counts_the_buyer_only(env: WriteEnv) -> None:
    await auto_credit(env)
    other = await total(env, buyer=BUYER_B)
    assert other["total"]["amount_minor"] == 0
    assert (await total(env))["total"]["amount_minor"] == 9_600


async def test_a_buyer_argument_cannot_name_another_buyer(env: WriteEnv) -> None:
    await auto_credit(env)
    result = await env.call(TOOL, {"buyer_id": BUYER_B}, buyer=BUYER_B)
    if result.is_error:
        assert result.structured_content["error"]["type"] == "ValidationError"
    else:  # an ignored argument: the acting buyer's own total
        assert result.structured_content["total"]["amount_minor"] == 0


async def test_an_auto_approval_leaves_the_window_after_thirty_days(env: WriteEnv) -> None:
    await auto_credit(env)
    env.clock.advance(29 * DAY)
    assert (await total(env))["total"]["amount_minor"] == 9_600
    env.clock.advance(2 * DAY)
    assert (await total(env))["total"]["amount_minor"] == 0


async def test_two_auto_approvals_add_up(env: WriteEnv) -> None:
    await auto_credit(env, "K-1", "96.00")
    await auto_credit(env, "K-2", "50.00")
    held = await env.store.auto_approved_total(BUYER, env.clock() - timedelta(days=30))
    assert sum(m.amount_minor for m in held) == 14_600
    assert (await total(env))["total"]["amount_minor"] == 14_600


async def test_reading_it_changes_nothing(env: WriteEnv) -> None:
    await auto_credit(env)
    since = env.clock() - timedelta(days=30)
    before = await env.store.auto_approved_total(BUYER, since)
    for _ in range(3):
        await total(env)
    assert await env.store.auto_approved_total(BUYER, since) == before
    assert len(await env.credit_notes()) == 1


# --- failures ----------------------------------------------------------------------------------
async def test_without_an_acting_buyer_it_is_unauthorized(env: WriteEnv) -> None:
    error = await env.err(TOOL, {}, buyer=None)
    assert error["type"] == "Unauthorized"


async def test_a_store_failure_is_a_typed_unavailable_error(
    env: WriteEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def down(*_a: Any, **_k: Any) -> Any:
        raise Unavailable("the mcp database is down", retryable=True)

    monkeypatch.setattr(env.store, "auto_approved_total", down)
    error = await env.err(TOOL, {})
    assert error["type"] == "Unavailable" and error["retryable"] is True


async def test_an_unknown_currency_is_a_validation_error(env: WriteEnv) -> None:
    error = await env.err(TOOL, {"currency": "XXXX"})
    assert error["type"] == "ValidationError"
