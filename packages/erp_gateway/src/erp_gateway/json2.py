"""Minimal async client for Odoo 19's JSON-2 API (erp-integration.md §2).

`POST /json/2/<model>/<method>` with `Authorization: bearer <key>` and `X-Odoo-Database`.
Keyword arguments only, plus the special `ids` and `context` keys (Odoo 19.0
`addons/rpc/controllers/json2.py`). Private (`_x`) methods are refused by Odoo; we refuse
them locally too. `/xmlrpc` and `/jsonrpc` are never used (AGENTS.md).
"""

from __future__ import annotations

import re
from types import TracebackType
from typing import Any, Self, cast

import httpx
from pydantic import SecretStr

from common.errors import HarborlineError, NotFound, Unauthorized, Unavailable, ValidationError

DEFAULT_TIMEOUT_S = 10.0  # erp-integration.md §9
_NAME = re.compile(r"^[A-Za-z0-9_.]+$")
_ERROR_KEYS = {"name", "message", "arguments", "debug"}
_MAX_MESSAGE = 500


class Json2Client:
    def __init__(
        self,
        base_url: str,
        database: str,
        api_key: SecretStr,
        *,
        timeout: float = DEFAULT_TIMEOUT_S,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._http = httpx.AsyncClient(
            timeout=timeout,
            transport=transport,
            headers={
                "Authorization": f"bearer {api_key.get_secret_value()}",
                "X-Odoo-Database": database,
                "Content-Type": "application/json",
                "User-Agent": "harborline-erp-gateway",
            },
        )
        self.request_paths: list[str] = []

    def __repr__(self) -> str:
        return f"Json2Client(base_url={self._base!r})"

    async def call(
        self,
        model: str,
        method: str,
        *,
        ids: list[int] | None = None,
        context: dict[str, Any] | None = None,
        **params: Any,
    ) -> Any:
        _check_name(model, "model")
        _check_name(method, "method")
        if method.startswith("_"):
            raise ValueError(f"private method {method!r} cannot be called over JSON-2")
        body: dict[str, Any] = dict(params)
        if ids is not None:
            body["ids"] = ids
        if context is not None:
            body["context"] = context
        path = f"/json/2/{model}/{method}"
        self.request_paths.append(path)
        try:
            resp = await self._http.post(f"{self._base}{path}", json=body)
        except httpx.TransportError as exc:
            raise Unavailable(
                f"Odoo unreachable: {type(exc).__name__}", details={"path": path}
            ) from None
        payload: Any = None
        try:
            payload = resp.json()
        except ValueError:
            payload = None
        if resp.status_code >= 400 or _is_error_body(payload):
            raise _map_error(resp.status_code, payload, path)
        return payload

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()


def _check_name(value: str, what: str) -> None:
    if not value or not _NAME.match(value):
        raise ValueError(f"invalid {what} name {value!r}")


def _is_error_body(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    body = cast(dict[str, Any], payload)
    return body.keys() >= _ERROR_KEYS and str(body.get("name", "")).startswith("odoo.exceptions.")


def _map_error(status: int, payload: Any, path: str) -> HarborlineError:
    name = ""
    message = f"HTTP {status}"
    if isinstance(payload, dict):
        body = cast(dict[str, Any], payload)
        name = str(body.get("name") or "")
        if body.get("message"):
            message = str(body["message"])
    message = message[:_MAX_MESSAGE]
    details = {"path": path, "status": status, "odoo_error": name or None}
    if status == 401 or name.endswith(("AccessError", "AccessDenied")):
        return Unauthorized(message, details=details)
    if status == 404 or name.endswith("MissingError"):
        return NotFound(message, details=details)
    if name.endswith(("ValidationError", "UserError")) or (status in (400, 422) and not name):
        return ValidationError(message, details=details)
    if status in (400, 422):
        return ValidationError(message, details=details)
    return Unavailable(message, details=details)


__all__ = ["DEFAULT_TIMEOUT_S", "Json2Client"]
