"""Webhook request verification (M3.1): signature, replay window, body limit, provider, From.

Every refused request must fail BEFORE any database or object-store use: the app is built with a
session factory that fails the test when called, and the object store / enqueuer are checked
for emptiness.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import importlib
from datetime import timedelta
from typing import Any

import pytest

from fakes.eml import load_eml
from fakes.intake_env import (
    ENDPOINT,
    FIXED_NOW,
    MAX_BODY,
    TEST_SECRET,
    ForbiddenSessionFactory,
    RecordingEnqueuer,
    build_app,
    make_settings,
    new_store,
    post_raw,
    sign_independent,
    signed_headers,
)

RAW = load_eml("order_status_new.eml")


class _Env:
    def __init__(self) -> None:
        self.store = new_store()
        self.enqueuer = RecordingEnqueuer()
        self.db = ForbiddenSessionFactory()
        self.app = build_app(
            make_settings(), session_factory=self.db, store=self.store, enqueuer=self.enqueuer
        )

    async def post(self, raw: bytes, headers: dict[str, str], path: str = ENDPOINT) -> Any:
        return await post_raw(self.app, raw, headers, path)

    async def post_expecting_db(self, raw: bytes, headers: dict[str, str]) -> None:
        """A request that passed verification: the app reaches for the (failing) database."""
        with contextlib.suppress(Exception):  # the failure is the stub's; the app may re-raise
            await self.post(raw, headers)
        assert self.db.calls > 0

    def assert_untouched(self) -> None:
        assert self.db.calls == 0
        assert self.store.objects == {}
        assert self.enqueuer.attempts == []


@pytest.fixture
def env() -> _Env:
    return _Env()


def _inbound() -> Any:
    return importlib.import_module("api.inbound")


# --- the wire format ----------------------------------------------------------------------
def test_sign_matches_an_independently_computed_hmac() -> None:
    expected = "v1=" + hmac.new(b"k" * 32, b"1765886400." + RAW, hashlib.sha256).hexdigest()
    assert _inbound().sign("k" * 32, "1765886400", RAW) == expected
    assert sign_independent("k" * 32, "1765886400", RAW) == expected


def test_inbound_job_id_is_deterministic_per_message() -> None:
    from uuid import UUID

    mid = UUID("12345678-1234-5678-1234-567812345678")
    assert _inbound().inbound_job_id(mid) == f"inbound:{mid}"


async def test_a_correctly_signed_request_passes_verification(env: _Env) -> None:
    await env.post_expecting_db(RAW, signed_headers(RAW))


# --- 401 cases --------------------------------------------------------------------------
def _headers_without(name: str) -> dict[str, str]:
    h = signed_headers(RAW)
    del h[name]
    return h


def _bad_signature_headers() -> dict[str, str]:
    h = signed_headers(RAW)
    h["X-Harborline-Signature"] = h["X-Harborline-Signature"][:-1] + (
        "0" if h["X-Harborline-Signature"][-1] != "0" else "1"
    )
    return h


def _other_body_headers() -> dict[str, str]:
    return signed_headers(RAW + b"\nextra")  # valid for another body


def _wrong_scheme_headers() -> dict[str, str]:
    h = signed_headers(RAW)
    h["X-Harborline-Signature"] = h["X-Harborline-Signature"].replace("v1=", "v2=", 1)
    return h


def _no_scheme_headers() -> dict[str, str]:
    h = signed_headers(RAW)
    h["X-Harborline-Signature"] = h["X-Harborline-Signature"].removeprefix("v1=")
    return h


def _other_secret_headers() -> dict[str, str]:
    return signed_headers(RAW, secret="another-secret-with-more-than-32-bytes")


def _malformed_timestamp(ts: str) -> dict[str, str]:
    return {
        "Content-Type": "message/rfc822",
        "X-Harborline-Timestamp": ts,
        "X-Harborline-Signature": sign_independent(TEST_SECRET, ts, RAW),  # signature itself valid
    }


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param(_headers_without("X-Harborline-Signature"), id="no-signature"),
        pytest.param(_headers_without("X-Harborline-Timestamp"), id="no-timestamp"),
        pytest.param({"Content-Type": "message/rfc822"}, id="no-headers"),
        pytest.param(_bad_signature_headers(), id="wrong-signature"),
        pytest.param(_other_body_headers(), id="signature-for-another-body"),
        pytest.param(_wrong_scheme_headers(), id="wrong-scheme-prefix"),
        pytest.param(_no_scheme_headers(), id="no-scheme-prefix"),
        pytest.param(_other_secret_headers(), id="other-secret"),
        pytest.param(_malformed_timestamp("yesterday"), id="timestamp-text"),
        pytest.param(_malformed_timestamp(""), id="timestamp-empty"),
        pytest.param(_malformed_timestamp("17658864.5"), id="timestamp-float"),
        pytest.param(_malformed_timestamp("-1"), id="timestamp-negative"),
    ],
)
async def test_unverifiable_requests_get_401_and_touch_nothing(
    env: _Env, headers: dict[str, str]
) -> None:
    r = await env.post(RAW, headers)
    assert r.status_code == 401
    assert r.json() == {"error": "invalid_signature"}
    env.assert_untouched()


@pytest.mark.parametrize("skew", [-301, 301, -3600, 3600, -(10**6)])
async def test_timestamp_outside_the_replay_window_is_refused(env: _Env, skew: int) -> None:
    r = await env.post(RAW, signed_headers(RAW, skew=skew))  # signature is valid for that ts
    assert r.status_code == 401
    assert r.json() == {"error": "invalid_signature"}
    env.assert_untouched()


@pytest.mark.parametrize("skew", [-300, 300, 0])
async def test_timestamp_exactly_at_the_window_edge_is_accepted(env: _Env, skew: int) -> None:
    await env.post_expecting_db(RAW, signed_headers(RAW, skew=skew))


async def test_window_follows_the_injected_clock() -> None:
    later = FIXED_NOW + timedelta(seconds=1000)
    app = build_app(make_settings(), clock=lambda: later)
    r = await post_raw(app, RAW, signed_headers(RAW, now=FIXED_NOW))  # 1000 s old for this clock
    assert r.status_code == 401


# --- other refusals ----------------------------------------------------------------------
@pytest.mark.parametrize("provider", ["sendgrid", "mailgun", "GENERIC", "unknown"])
async def test_unknown_provider_is_404(env: _Env, provider: str) -> None:
    r = await env.post(RAW, signed_headers(RAW), f"/v1/inbound/email/{provider}")
    assert r.status_code == 404
    env.assert_untouched()


async def test_body_over_the_limit_is_413(env: _Env) -> None:
    big = RAW + b"X-Pad: " + b"a" * MAX_BODY + b"\n"
    assert len(big) > MAX_BODY
    r = await env.post(big, signed_headers(big))
    assert r.status_code == 413
    env.assert_untouched()


async def test_message_without_from_header_is_400(env: _Env) -> None:
    raw = (
        b"Message-ID: <nofrom@nordhavn.example>\nTo: support@harborline.example\nSubject: x\n\nhi\n"
    )
    r = await env.post(raw, signed_headers(raw))
    assert r.status_code == 400
    assert r.json() == {"error": "invalid_message"}
    assert env.db.calls == 0
    assert env.enqueuer.attempts == []
