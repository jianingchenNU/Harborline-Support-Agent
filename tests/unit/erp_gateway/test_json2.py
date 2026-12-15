"""Unit tests for the Odoo JSON-2 client (M1.3). httpx.MockTransport only; no network."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from common.errors import HarborlineError, NotFound, Unauthorized, Unavailable, ValidationError
from erp_gateway.json2 import Json2Client

KEY = "k3y-SECRET-0123456789abcdef"
BASE = "http://odoo.test:8069"

Handler = Callable[[httpx.Request], httpx.Response]


def _client(handler: Handler, base_url: str = BASE, **kw: Any) -> Json2Client:
    return Json2Client(
        base_url,
        "harborline",
        SecretStr(KEY),
        transport=httpx.MockTransport(handler),
        **kw,
    )


def _ok(payload: Any = True) -> Handler:
    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    return handler


def _err(status: int, name: str | None, message: str = "boom") -> Handler:
    body: dict[str, Any] = {"message": message, "arguments": [], "context": {}, "debug": ""}
    if name is not None:
        body["name"] = name

    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=body)

    return handler


# --- request shape --------------------------------------------------------------------------
async def test_url_shape_and_trailing_slash() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json=[])

    async with _client(handler, BASE + "/") as c:
        await c.call("res.partner", "search_read")
    assert len(seen) == 1
    assert seen[0].method == "POST"
    assert str(seen[0].url) == f"{BASE}/json/2/res.partner/search_read"


async def test_headers() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json=1)

    async with _client(handler) as c:
        await c.call("res.partner", "search_count")
    h = seen[0].headers
    assert h["authorization"] == f"bearer {KEY}"
    assert h["x-odoo-database"] == "harborline"
    assert h["content-type"].startswith("application/json")
    assert h["user-agent"] == "harborline-erp-gateway"


async def test_body_only_kwargs_by_default() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json=[])

    async with _client(handler) as c:
        await c.call("sale.order", "search_read", domain=[["id", ">", 1]], fields=["name"], limit=5)
    assert json.loads(seen[0].content) == {
        "domain": [["id", ">", 1]],
        "fields": ["name"],
        "limit": 5,
    }


async def test_body_empty_object_without_params() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json=None)

    async with _client(handler) as c:
        await c.call("res.partner", "fields_get")
    assert json.loads(seen[0].content) == {}


async def test_ids_and_context_included_when_given() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json=True)

    async with _client(handler) as c:
        await c.call("sale.order", "write", ids=[1, 2], context={"lang": "en_US"}, vals={"a": 1})
        await c.call("sale.order", "action_cancel", ids=[], context={})
    assert json.loads(seen[0].content) == {
        "ids": [1, 2],
        "context": {"lang": "en_US"},
        "vals": {"a": 1},
    }
    # Empty-but-not-None values are still sent.
    assert json.loads(seen[1].content) == {"ids": [], "context": {}}


@pytest.mark.parametrize("payload", [None, True, 7, "s", [1, 2], {"a": [1]}])
async def test_returns_decoded_json(payload: Any) -> None:
    async with _client(_ok(payload)) as c:
        assert await c.call("res.partner", "x") == payload


def test_default_timeout_value() -> None:
    c = Json2Client(BASE, "db", SecretStr(KEY))
    assert c._http.timeout.read == 10.0  # pyright: ignore[reportPrivateUsage]


def test_custom_timeout_value() -> None:
    c = Json2Client(BASE, "db", SecretStr(KEY), timeout=3.5)
    assert c._http.timeout.read == 3.5  # pyright: ignore[reportPrivateUsage]


# --- local guards ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("model", "method"),
    [
        ("res.partner", "_private"),
        ("res.partner", "__init__"),
        ("res.partner", ""),
        ("", "search"),
        ("res/partner", "search"),
        ("res.partner", "a/b"),
        ("res.partner", "a b"),
        ("res partner", "search"),
        ("res.partner", "a\tb"),
        ("res.partner", "a\nb"),
    ],
)
async def test_local_guards_raise_before_request(model: str, method: str) -> None:
    calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.path)
        return httpx.Response(200, json=1)

    async with _client(handler) as c:
        with pytest.raises(ValueError):  # noqa: PT011
            await c.call(model, method)
        assert c.request_paths == []
    assert calls == []


# --- error mapping --------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("status", "name", "expected"),
    [
        (401, None, Unauthorized),
        (401, "odoo.exceptions.AccessDenied", Unauthorized),
        (403, "odoo.exceptions.AccessError", Unauthorized),
        (500, "odoo.exceptions.AccessError", Unauthorized),
        (200, "odoo.exceptions.AccessDenied", Unauthorized),
        (404, None, NotFound),
        (404, "odoo.exceptions.MissingError", NotFound),
        (500, "odoo.exceptions.MissingError", NotFound),
        (422, "odoo.exceptions.ValidationError", ValidationError),
        (500, "odoo.exceptions.ValidationError", ValidationError),
        (500, "odoo.exceptions.UserError", ValidationError),
        (400, "odoo.exceptions.UserError", ValidationError),
        (422, None, ValidationError),
        (400, None, ValidationError),
        (500, None, Unavailable),
        (502, None, Unavailable),
        (503, None, Unavailable),
        (500, "builtins.RuntimeError", Unavailable),
        (500, "odoo.exceptions.RedirectWarning", Unavailable),
    ],
)
async def test_error_mapping(
    status: int, name: str | None, expected: type[HarborlineError]
) -> None:
    async with _client(_err(status, name, "odoo says no")) as c:
        with pytest.raises(expected) as ei:
            await c.call("res.partner", "read", ids=[1])
    assert type(ei.value) is expected
    assert "odoo says no" in ei.value.message


async def test_retryable_flags() -> None:
    async with _client(_err(503, None)) as c:
        with pytest.raises(Unavailable) as ei:
            await c.call("m", "x")
    assert ei.value.retryable is True
    async with _client(_err(401, None)) as c:
        with pytest.raises(Unauthorized) as ei2:
            await c.call("m", "x")
    assert ei2.value.retryable is False


async def test_message_truncated_to_500() -> None:
    async with _client(_err(422, "odoo.exceptions.ValidationError", "x" * 2000)) as c:
        with pytest.raises(ValidationError) as ei:
            await c.call("m", "x")
    assert "x" * 500 in ei.value.message
    assert "x" * 501 not in ei.value.message


@pytest.mark.parametrize(
    "exc",
    [
        httpx.ReadTimeout("t"),
        httpx.ConnectTimeout("t"),
        httpx.ConnectError("refused"),
        httpx.ReadError("reset"),
        httpx.RemoteProtocolError("bad"),
    ],
)
async def test_transport_errors_map_to_unavailable(exc: Exception) -> None:
    def handler(_req: httpx.Request) -> httpx.Response:
        raise exc

    async with _client(handler) as c:
        with pytest.raises(Unavailable) as ei:
            await c.call("m", "x")
    assert ei.value.retryable is True


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422, 500, 503])
async def test_key_never_in_error_str_or_repr(status: int) -> None:
    # Our code must never add the key to the error text.
    async with _client(_err(status, None, "denied")) as c:
        with pytest.raises(HarborlineError) as ei:
            await c.call("m", "x")
    for text in (str(ei.value), repr(ei.value), repr(ei.value.details), str(ei.value.to_dict())):
        assert KEY not in text


@pytest.mark.parametrize(
    "exc",
    [httpx.ConnectError("refused"), httpx.ReadTimeout("slow")],
)
async def test_key_not_in_transport_error(exc: Exception) -> None:
    def handler(_req: httpx.Request) -> httpx.Response:
        raise exc

    async with _client(handler) as c:
        with pytest.raises(Unavailable) as ei:
            await c.call("m", "x")
    assert KEY not in str(ei.value)
    assert KEY not in repr(ei.value)


def test_key_not_in_client_repr() -> None:
    c = Json2Client(BASE, "db", SecretStr(KEY))
    assert KEY not in repr(c)
    assert KEY not in str(c)


# --- request_paths --------------------------------------------------------------------------
async def test_request_paths_records_only_json2_paths() -> None:
    async with _client(_ok([])) as c:
        await c.call("res.partner", "search_read")
        await c.call("sale.order", "read", ids=[1])
        assert c.request_paths == [
            "/json/2/res.partner/search_read",
            "/json/2/sale.order/read",
        ]
    assert all(p.startswith("/json/2/") for p in c.request_paths)
    assert not any("xmlrpc" in p or "jsonrpc" in p for p in c.request_paths)


async def test_request_paths_recorded_even_on_error() -> None:
    async with _client(_err(500, None)) as c:
        with pytest.raises(Unavailable):
            await c.call("res.partner", "x")
        assert c.request_paths == ["/json/2/res.partner/x"]


async def test_request_paths_exclude_base_url_prefix_query_free() -> None:
    async with _client(_ok(1)) as c:
        await c.call("res.partner", "x")
    assert c.request_paths == ["/json/2/res.partner/x"]


async def test_context_manager_closes() -> None:
    c = _client(_ok(1))
    async with c as inner:
        assert inner is c
    await c.aclose()  # idempotent
