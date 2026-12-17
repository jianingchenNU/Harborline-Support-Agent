# ruff: noqa: PT018
"""`agent.contacts.McpContactLookup` (M3.3): the worker finds the buyer through commerce-mcp's
`find_contact_by_email`, which needs no acting buyer. Real in-memory server on FakeErpAdapter."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

import pytest
from mcp import Client
from mcp.types import CallToolResult

from common.errors import Unavailable
from fakes.mcp_write_env import WriteEnv

pytestmark = pytest.mark.asyncio


def _lookup_cls() -> Any:
    return importlib.import_module("agent.contacts").McpContactLookup


class Recorder:
    """`call_tool(name, arguments)` over the in-memory server; keeps every call exactly."""

    def __init__(self, env: WriteEnv) -> None:
        self.env = env
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    async def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.calls.append((args, kwargs))
        name, arguments = args
        async with Client(self.env.server, raise_exceptions=True) as client:
            return await client.call_tool(name, arguments)


@pytest.fixture
def env(tmp_path: Path) -> WriteEnv:
    return WriteEnv(tmp_path)


async def test_known_verified_contact(env: WriteEnv) -> None:
    rec = Recorder(env)
    info = await _lookup_cls()(rec).find_by_email("anna.berg@nordhavn.example")
    assert info is not None
    assert (info.contact_id, info.buyer_id, info.verified) == ("C-10421-3", "B-10421", True)
    assert info.email.lower() == "anna.berg@nordhavn.example"


async def test_lookup_is_case_insensitive_through_the_tool(env: WriteEnv) -> None:
    info = await _lookup_cls()(Recorder(env)).find_by_email("ANNA.Berg@Nordhavn.example")
    assert info is not None and info.contact_id == "C-10421-3"
    assert info.email.lower() == "anna.berg@nordhavn.example"  # compared with the From address


async def test_unverified_contact_is_returned_as_unverified(env: WriteEnv) -> None:
    info = await _lookup_cls()(Recorder(env)).find_by_email("someone@elsewhere.example")
    assert info is not None
    assert (info.contact_id, info.buyer_id, info.verified) == ("C-10421-2", "B-10421", False)


async def test_unknown_address_is_none(env: WriteEnv) -> None:
    assert await _lookup_cls()(Recorder(env)).find_by_email("nobody@evil.example") is None


async def test_the_call_carries_only_the_email_and_no_meta(env: WriteEnv) -> None:
    rec = Recorder(env)
    await _lookup_cls()(rec).find_by_email("anna.berg@nordhavn.example")
    assert len(rec.calls) == 1
    args, kwargs = rec.calls[0]
    assert args == ("find_contact_by_email", {"email": "anna.berg@nordhavn.example"})
    assert kwargs == {}  # nothing else: no _meta, no acting buyer, no ticket, no sender_verified


def _error_result(type_: str, retryable: bool = False) -> CallToolResult:
    return CallToolResult(
        content=[],
        structured_content={
            "error": {"type": type_, "message": "x", "retryable": retryable, "details": {}}
        },
        is_error=True,
    )


def _fixed(result: Any = None, exc: Exception | None = None) -> Any:
    async def call_tool(name: str, arguments: dict[str, Any]) -> Any:
        if exc is not None:
            raise exc
        return result

    return call_tool


async def test_not_found_error_result_is_none() -> None:
    assert (
        await _lookup_cls()(_fixed(_error_result("NotFound"))).find_by_email("a@b.example") is None
    )


async def test_unavailable_error_result_raises_unavailable() -> None:
    with pytest.raises(Unavailable):
        await _lookup_cls()(_fixed(_error_result("Unavailable", True))).find_by_email("a@b.example")


async def test_transport_exception_raises_unavailable() -> None:
    lookup = _lookup_cls()(_fixed(exc=ConnectionError("mcp down")))
    with pytest.raises(Unavailable):
        await lookup.find_by_email("a@b.example")


@pytest.mark.parametrize("type_", ["Unauthorized", "ValidationError", "Conflict", "Whatever"])
async def test_any_other_error_type_fails_closed_as_unavailable(type_: str) -> None:
    with pytest.raises(Unavailable):
        await _lookup_cls()(_fixed(_error_result(type_))).find_by_email("a@b.example")


async def test_error_result_without_a_typed_envelope_fails_closed() -> None:
    odd = CallToolResult(content=[], is_error=True)
    with pytest.raises(Unavailable):
        await _lookup_cls()(_fixed(odd)).find_by_email("a@b.example")


async def test_a_success_result_without_structured_content_fails_closed() -> None:
    with pytest.raises(Unavailable):
        await _lookup_cls()(_fixed(CallToolResult(content=[]))).find_by_email("a@b.example")
