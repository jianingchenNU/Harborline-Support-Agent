"""M7.B4: what the API refuses before it reads the database (origin rule, cookie shape, login
body), and the headers of those refusals. No database: the session factory raises when used.

Brief rules 2, 6, 7, 9; contract: rest-api.md "Session (M7.B4)", openapi-console.json.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from fakes.intake_env import ForbiddenSessionFactory, build_app, make_settings
from fakes.m7b4_env import (
    APPROVALS,
    CONSOLE,
    COOKIE,
    EVIL_ORIGIN,
    LOGIN,
    LOGOUT,
    ME,
    ORIGIN,
    console_headers,
    cookie_header,
)

REPO = Path(__file__).resolve().parents[3]
SID = "A" * 43
TOKEN = "hlpat_" + "B" * 43
ID = "00000000-0000-0000-0000-000000000000"
DECISION = f"{APPROVALS}/{ID}/decision"
TAKEOVER = f"/v1/tickets/{ID}/takeover"
COOKIE_WRITES = [LOGOUT, DECISION, TAKEOVER]
ASCII = st.text(alphabet=st.characters(min_codepoint=32, max_codepoint=126), max_size=60)


async def call(
    method: str,
    path: str,
    headers: Any = None,
    *,
    content: bytes = b"",
    **settings_values: Any,
) -> tuple[httpx.Response, ForbiddenSessionFactory]:
    factory = ForbiddenSessionFactory()
    app = build_app(make_settings(**settings_values), session_factory=factory)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://t"
    ) as client:
        return await client.request(method, path, headers=headers, content=content), factory


def write_request(path: str, headers: Any) -> tuple[str, str, list[tuple[str, str]], bytes]:
    """A cookie write of the console, or the login (which has no cookie)."""
    items = list(headers.items()) if isinstance(headers, dict) else list(headers)
    if path == LOGIN:
        items.append(("Content-Type", "application/json"))
        return "POST", path, items, b'{"access_token": "%s"}' % TOKEN.encode()
    items.append(cookie_header(SID))
    return "POST", path, items, b""


def assert_origin_refused(response: httpx.Response, factory: ForbiddenSessionFactory) -> None:
    assert response.status_code == 403, f"{response.status_code} {response.text}"
    assert response.json() == {"error": "origin_not_allowed"}
    assert "set-cookie" not in response.headers
    assert factory.calls == 0, "refused before the session is read and before any write"


def assert_private_headers(response: httpx.Response) -> None:
    assert response.headers.get("cache-control") == "no-store"
    assert response.headers.get("x-content-type-options") == "nosniff"


BAD_HEADERS: dict[str, list[tuple[str, str]]] = {
    "console header missing": list(console_headers(console=None).items()),
    "console header 0": list(console_headers(console="0").items()),
    "console header true": list(console_headers(console="true").items()),
    "console header empty": list(console_headers(console="").items()),
    "console header twice": [*console_headers().items(), (CONSOLE, "1")],
    "site cross-site": list(console_headers(site="cross-site").items()),
    "site same-site": list(console_headers(site="same-site").items()),
    "site none": list(console_headers(site="none").items()),
    "site cross-site, no origin": list(console_headers(site="cross-site", origin=None).items()),
    "site twice": [*console_headers().items(), ("Sec-Fetch-Site", "same-origin")],
    "origin other host": list(console_headers(origin=EVIL_ORIGIN).items()),
    "origin wrong port": list(console_headers(origin="http://localhost:3001").items()),
    "origin no port": list(console_headers(origin="http://localhost").items()),
    "origin wrong scheme": list(console_headers(origin="https://localhost:3000").items()),
    "origin 127.0.0.1": list(console_headers(origin="http://127.0.0.1:3000").items()),
    "origin suffix": list(console_headers(origin=ORIGIN + ".evil.example").items()),
    "origin trailing slash": list(console_headers(origin=ORIGIN + "/").items()),
    "origin upper case": list(console_headers(origin=ORIGIN.upper()).items()),
    "origin null": list(console_headers(origin="null").items()),
    "origin null, no site": list(console_headers(origin="null", site=None).items()),
    "origin empty": list(console_headers(origin="", site=None).items()),
    "origin wrong, no site": list(console_headers(origin=EVIL_ORIGIN, site=None).items()),
    "origin twice": [*console_headers().items(), ("Origin", ORIGIN)],
    "neither origin nor site": list(console_headers(origin=None, site=None).items()),
    "nothing at all": [],
}


@pytest.mark.parametrize("path", [LOGIN, *COOKIE_WRITES])
@pytest.mark.parametrize("case", sorted(BAD_HEADERS))
async def test_a_write_from_the_wrong_origin_is_403_before_any_database_read(
    case: str, path: str
) -> None:
    method, url, headers, content = write_request(path, BAD_HEADERS[case])
    response, factory = await call(method, url, headers, content=content)
    assert_origin_refused(response, factory)
    assert_private_headers(response)


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
async def test_every_method_that_is_not_get_or_head_needs_the_origin_headers(method: str) -> None:
    response, factory = await call(method, f"{APPROVALS}/{ID}", [cookie_header(SID)])
    assert_origin_refused(response, factory)


async def test_the_configured_origin_is_the_one_that_counts() -> None:
    """The default origin is refused when another one is configured."""
    method, url, headers, content = write_request(DECISION, console_headers())
    response, factory = await call(
        method, url, headers, content=content, console_origin="https://console.harborline.example"
    )
    assert_origin_refused(response, factory)


@settings(max_examples=40, deadline=None)
@given(origin=ASCII, path=st.sampled_from([LOGIN, *COOKIE_WRITES]))
async def test_property_any_other_origin_is_refused(origin: str, path: str) -> None:
    assume(origin.strip() != ORIGIN)
    method, url, headers, content = write_request(path, console_headers(origin=origin))
    response, factory = await call(method, url, headers, content=content)
    assert_origin_refused(response, factory)


@settings(max_examples=30, deadline=None)
@given(site=ASCII, path=st.sampled_from([LOGIN, *COOKIE_WRITES]))
async def test_property_any_other_fetch_site_is_refused(site: str, path: str) -> None:
    assume(site.strip() != "same-origin")
    method, url, headers, content = write_request(path, console_headers(site=site))
    response, factory = await call(method, url, headers, content=content)
    assert_origin_refused(response, factory)


# --- the shape of the credentials (rule 2): refused before any database read ---------------------
BAD_COOKIES: dict[str, list[tuple[str, str]]] = {
    "empty": [cookie_header("")],
    "short": [cookie_header("abc")],
    "42 characters": [cookie_header("A" * 42)],
    "44 characters": [cookie_header("A" * 44)],
    "padding": [cookie_header("A" * 42 + "=")],
    "not base64url": [cookie_header("A" * 42 + "!")],
    "a space": [cookie_header("A" * 21 + " " + "A" * 21)],
    "twice in one header": [("Cookie", f"{COOKIE}={SID}; {COOKIE}={SID}")],
    "twice in two headers": [cookie_header(SID), cookie_header("C" * 43)],
    "a good one and a bad one": [("Cookie", f"{COOKIE}=x; {COOKIE}={SID}")],
}


@pytest.mark.parametrize("path", [APPROVALS, ME, f"/v1/tickets/{ID}"])
@pytest.mark.parametrize("case", sorted(BAD_COOKIES))
async def test_a_malformed_or_repeated_cookie_is_401_before_any_database_read(
    case: str, path: str
) -> None:
    response, factory = await call("GET", path, BAD_COOKIES[case])
    assert response.status_code == 401, f"{response.status_code} {response.text}"
    assert response.json() == {"error": "unauthenticated"}
    assert factory.calls == 0


@settings(max_examples=40, deadline=None)
@given(value=ASCII)
async def test_property_a_cookie_of_another_shape_is_401_before_any_database_read(
    value: str,
) -> None:
    assume(";" not in value and '"' not in value)
    assume(re.fullmatch(r"[A-Za-z0-9_-]{43}", value.strip()) is None)
    response, factory = await call("GET", APPROVALS, [cookie_header(value)])
    assert response.status_code == 401
    assert factory.calls == 0


@pytest.mark.parametrize(
    "authorization",
    [f"Bearer {TOKEN}", "Bearer hlpat_short", "Basic dXNlcjpwYXNz", ""],
)
@pytest.mark.parametrize("path", [APPROVALS, ME])
async def test_an_authorization_header_and_the_cookie_together_are_401(
    path: str, authorization: str
) -> None:
    response, factory = await call(
        "GET", path, [("Authorization", authorization), cookie_header(SID)]
    )
    assert response.status_code == 401, f"{response.status_code} {response.text}"
    assert response.json() == {"error": "unauthenticated"}
    assert factory.calls == 0


@pytest.mark.parametrize(("method", "path"), [("GET", ME), ("POST", LOGOUT)])
async def test_the_session_routes_need_a_credential(method: str, path: str) -> None:
    response, factory = await call(method, path, console_headers())
    assert response.status_code == 401, f"{response.status_code} {response.text}"
    assert response.json() == {"error": "unauthenticated"}
    assert factory.calls == 0
    assert_private_headers(response)


# --- the login body (rule 7) ---------------------------------------------------------------------
JSON_TYPE = "application/json"
BAD_BODIES: dict[str, tuple[str | None, bytes]] = {
    "not JSON": (JSON_TYPE, b"{" + TOKEN.encode()),
    "empty": (JSON_TYPE, b""),
    "a form": ("application/x-www-form-urlencoded", b"access_token=" + TOKEN.encode()),
    "text/plain": ("text/plain", b'{"access_token": "%s"}' % TOKEN.encode()),
    "no content type": (None, b'{"access_token": "%s"}' % TOKEN.encode()),
    "no field": (JSON_TYPE, b"{}"),
    "another field": (JSON_TYPE, b'{"access_token": "%s", "x": 1}' % TOKEN.encode()),
    "a number": (JSON_TYPE, b'{"access_token": 7}'),
    "another JSON type": ("application/x+json", b'{"access_token": "%s"}' % TOKEN.encode()),
    "not UTF-8": (JSON_TYPE, b'{"access_token": "\xff%s"}' % TOKEN.encode()),
    "a list": (JSON_TYPE, b'["%s"]' % TOKEN.encode()),
}


@pytest.mark.parametrize("case", sorted(BAD_BODIES))
async def test_a_login_body_that_is_not_json_is_422_and_nothing_is_echoed(case: str) -> None:
    content_type, body = BAD_BODIES[case]
    headers = console_headers()
    if content_type is not None:
        headers["Content-Type"] = content_type
    response, factory = await call("POST", LOGIN, headers, content=body)
    assert response.status_code == 422, f"{response.status_code} {response.text}"
    assert response.json() == {"error": "validation_error"}
    assert "hlpat_" not in response.text
    assert "set-cookie" not in response.headers
    assert factory.calls == 0
    assert_private_headers(response)


async def test_an_answer_to_an_unforeseen_error_is_private_too() -> None:
    """The database fails: 500, nothing secret, no cookie."""
    method, url, headers, content = write_request(LOGIN, console_headers())
    response, factory = await call(method, url, headers, content=content)
    assert (response.status_code, response.text) == (500, "Internal Server Error")
    assert factory.calls == 1
    assert "set-cookie" not in response.headers
    assert_private_headers(response)


# --- headers of every answer (rule 9) and no CORS (rule 6) ---------------------------------------
@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", APPROVALS), ("GET", f"/v1/tickets/{ID}"), ("POST", DECISION), ("GET", ME)],
)
async def test_a_401_is_not_stored_and_not_sniffed(method: str, path: str) -> None:
    response, _ = await call(method, path)
    assert response.status_code == 401, f"{response.status_code} {response.text}"
    assert_private_headers(response)


@pytest.mark.parametrize("path", [LOGIN, LOGOUT, ME, APPROVALS, DECISION, TAKEOVER])
@pytest.mark.parametrize("method", ["OPTIONS", "GET", "POST"])
async def test_no_answer_has_a_cors_header(method: str, path: str) -> None:
    response, _ = await call(
        method,
        path,
        {
            "Origin": EVIL_ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": CONSOLE,
        },
    )
    assert [h for h in response.headers if h.lower().startswith("access-control-")] == []


# --- the setting (rule 6) ------------------------------------------------------------------------
def origin_of(settings_: Any) -> str:
    return settings_.console_origin


def create(**settings_values: Any) -> Any:
    return build_app(make_settings(**settings_values))


def test_the_default_console_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CONSOLE_ORIGIN", raising=False)
    assert origin_of(make_settings()) == ORIGIN


@pytest.mark.parametrize(
    "value",
    [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "https://console.harborline.example",
        "https://console.harborline.example:8443",
        "http://console:3000",
    ],
)
def test_an_origin_is_accepted(value: str, monkeypatch: pytest.MonkeyPatch) -> None:
    assert origin_of(make_settings(console_origin=value)) == value
    monkeypatch.setenv("CONSOLE_ORIGIN", value)
    assert origin_of(make_settings()) == value
    assert create() is not None


BAD_ORIGINS = [
    "*",
    "null",
    "http://*",
    "http://*.harborline.example",
    "localhost:3000",
    "//localhost:3000",
    "http://",
    "http://localhost:3000/",
    "http://localhost:3000/console",
    "http://localhost:3000?a=1",
    "http://localhost:3000#a",
    "http://user@localhost:3000",
    "http://localhost:abc",
    "http://localhost:99999",
    "http://localhost:",
    "http://localhost:3000,http://evil.example",
    "http://localhost:3000 http://evil.example",
    "",
    "http://localhost:80",
    "https://console.harborline.example:443",
    "ftp://localhost:3000",
    "HTTP://localhost:3000",
    "http://Localhost:3000",
    "http://localhost:03000",
    "http://localhost:3000\n",
]


@pytest.mark.parametrize("value", BAD_ORIGINS)
def test_the_api_refuses_to_start_with_something_else(value: str) -> None:
    with pytest.raises((ValueError, RuntimeError)) as refused:
        create(console_origin=value)
    assert "console_origin" in str(refused.value).lower()


@pytest.mark.parametrize("value", ["*", "null", "http://localhost:3000/"])
def test_the_environment_variable_is_checked_too(
    value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CONSOLE_ORIGIN", value)
    with pytest.raises((ValidationError, RuntimeError)):
        create()


def test_the_example_settings_name_the_console_origin() -> None:
    lines = (REPO / ".env.example").read_text().splitlines()
    assert any(re.match(r"#? ?CONSOLE_ORIGIN=", line) for line in lines)
