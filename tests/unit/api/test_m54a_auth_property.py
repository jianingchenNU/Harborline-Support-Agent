# ruff: noqa: E501
"""M5.4a Hypothesis: any Authorization value that is not `Bearer hlpat_` + 43 base64url chars is
refused with 401 BEFORE any database read (plan §3.1, §11.3), whatever the body is.

Interface fixed for the implementer: `api.app.create_app(settings, checks={}, session_factory=...)`
uses that `session_factory` for the authentication read; the protected prefixes are `/v1/approvals` and
`/v1/tickets` (`/v1/inbound/...` keeps its HMAC; a middleware refuses missing/malformed headers before routing, researcher note 2026-12-20: a
dependency alone gives 422 for an invalid body first). The unauthenticated body is
`{"error": "unauthenticated"}` with `WWW-Authenticate: Bearer`.
"""

from __future__ import annotations

import re

import httpx
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from fakes.intake_env import ForbiddenSessionFactory, build_app, make_settings

TOKEN_RE = re.compile(r"^hlpat_[A-Za-z0-9_-]{43}$")
PATHS = [
    "/v1/approvals",
    "/v1/approvals/00000000-0000-0000-0000-000000000000",
    "/v1/tickets/x/takeover",
]
HEADER_TEXT = st.text(alphabet=st.characters(min_codepoint=32, max_codepoint=126), max_size=120)


def valid_header(value: str) -> bool:
    return value.startswith("Bearer ") and TOKEN_RE.match(value[len("Bearer ") :]) is not None


async def call(
    headers: dict[str, str],
    *,
    method: str = "GET",
    path: str = "/v1/approvals",
    content: bytes = b"",
) -> tuple[httpx.Response, ForbiddenSessionFactory]:
    factory = ForbiddenSessionFactory()
    app = build_app(make_settings(), session_factory=factory)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        return await c.request(method, path, headers=headers, content=content), factory


def assert_plain_401(resp: httpx.Response) -> None:
    assert resp.status_code == 401
    assert resp.json() == {"error": "unauthenticated"}
    assert resp.headers["www-authenticate"] == "Bearer"


@settings(
    max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(value=HEADER_TEXT, path=st.sampled_from(PATHS), body=st.binary(max_size=40))
async def test_a_malformed_authorization_header_is_401_before_any_database_read(
    value: str, path: str, body: bytes
) -> None:
    if valid_header(value):
        return
    resp, factory = await call({"Authorization": value}, method="POST", path=path, content=body)
    assert_plain_401(resp)
    assert factory.calls == 0


@settings(max_examples=30, deadline=None)
@given(
    token=st.from_regex(r"hlpat_[A-Za-z0-9_-]{0,60}", fullmatch=True).filter(
        lambda t: not TOKEN_RE.match(t)
    )
)
async def test_a_wrong_length_hlpat_token_is_401_before_any_database_read(token: str) -> None:
    resp, factory = await call({"Authorization": f"Bearer {token}"})
    assert_plain_401(resp)
    assert factory.calls == 0


async def test_no_authorization_header_and_an_invalid_json_body_is_401_not_422() -> None:
    """S15: auth is checked before the body is validated."""
    for content in (b"{not json", b'{"decision": 42}', b""):
        resp, factory = await call(
            {"Content-Type": "application/json"}, method="POST",
            path="/v1/approvals/00000000-0000-0000-0000-000000000000/decision", content=content,
        )  # fmt: skip
        assert_plain_401(resp)
        assert factory.calls == 0


async def test_a_non_ascii_bearer_value_is_401_not_500() -> None:
    """hmac.compare_digest raises TypeError on non-ASCII str (researcher note)."""
    for raw in ("Bearer hlpat_é" + "a" * 42, "Bearer hlpat_" + "é" * 43, "Bearer \u00ff"):
        factory = ForbiddenSessionFactory()
        app = build_app(make_settings(), session_factory=factory)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as c:
            resp = await c.get("/v1/approvals", headers=[(b"authorization", raw.encode("utf-8"))])
        assert_plain_401(resp)
        assert factory.calls == 0


async def test_the_unprotected_routes_stay_open() -> None:
    factory = ForbiddenSessionFactory()
    app = build_app(make_settings(), session_factory=factory)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.get("/healthz")).status_code == 200
    assert factory.calls == 0
