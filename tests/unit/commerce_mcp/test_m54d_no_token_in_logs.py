# ruff: noqa: PT018
"""M5.4d (T-SEC-7c, T-SEC-4 commerce-mcp half): commerce-mcp never logs or returns an approval
token, whether the token is valid, malformed, expired or replayed (m5b-plan §9: "(c) a malformed, an
expired and a replayed token sent to the real commerce-mcp app in-process -> its captured logs and
response bodies contain no token").

Owner decisions binding these tests (quoted):
- mandate 2026-12-19: "no token in checkpoints or logs";
- plan §9: "commerce-mcp: its error responses and logs never contain `_meta.approval_token`
  (existing rule)".

The logs are captured BEFORE the redaction processor: structlog events as the code emits them
(`structlog.testing.capture_logs`, which replaces the configured processors) and the stdlib
records (`caplog`, at DEBUG on the root logger). A token the redaction processor would mask is
therefore still a failure here: the rule is that code never logs it (the processor is defence in
depth). In-process commerce-mcp over the FakeErpAdapter and the in-memory store.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from structlog.testing import capture_logs

from fakes.erp_builders import idem_key
from fakes.mcp_write_env import SO, WriteEnv, eur

pytestmark = pytest.mark.asyncio

JWT_SHAPE = re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]+")


@pytest.fixture
def env(tmp_path: Path) -> WriteEnv:
    return WriteEnv(tmp_path, delivered_on=date(2026, 12, 5))


@pytest.fixture
def raw_logs(caplog: pytest.LogCaptureFixture) -> Iterator[list[Any]]:
    caplog.set_level(logging.DEBUG)
    with capture_logs() as events:
        yield events


def everything_logged(events: list[Any], caplog: pytest.LogCaptureFixture) -> str:
    stdlib = [r.getMessage() + repr(r.args) + (r.exc_text or "") for r in caplog.records]
    traces = [repr(r.exc_info) for r in caplog.records if r.exc_info]
    return json.dumps([events, stdlib, traces], default=repr)


async def credit(
    env: WriteEnv, token_for: str | None = None, **kw: Any
) -> tuple[dict[str, Any], str]:
    claim = await env.claim_for(SO, eur("1150.00"))
    key = idem_key("m54d")
    token = env.token("issue_credit_note", key, amount=eur("1150.00"), claim_id=claim, **kw)
    args = await env.credit_args(key, eur("1150.00"), claim_id=claim, token=token)
    return args, token


def assert_clean(text: str, *tokens: str) -> None:
    for token in tokens:
        assert token not in text
        for part in token.split("."):
            assert len(part) < 24 or part not in text, "a segment of the token appears"
    assert JWT_SHAPE.search(text) is None


async def test_a_successful_write_with_a_valid_token_logs_and_returns_no_token(
    env: WriteEnv, raw_logs: list[Any], caplog: pytest.LogCaptureFixture
) -> None:
    args, token = await credit(env)
    result = await env.call("issue_credit_note", args)
    assert not result.is_error, result.structured_content
    assert_clean(everything_logged(raw_logs, caplog), token)
    assert_clean(json.dumps([result.structured_content, [str(c) for c in result.content]]), token)


async def test_a_malformed_token_is_not_logged_or_echoed(
    env: WriteEnv, raw_logs: list[Any], caplog: pytest.LogCaptureFixture
) -> None:
    args, _ = await credit(env)
    junk = "eyJhbGciOiJFZERTQSJ9.eyJzZWNyZXQiOiJzaG91bGQtbm90LWFwcGVhciJ9.c2lnbmF0dXJlLWJ5dGVz"
    args["approval_token"] = junk
    error = await env.err("issue_credit_note", args)
    assert_clean(everything_logged(raw_logs, caplog), junk)
    assert_clean(json.dumps(error), junk)
    assert "should-not-appear" not in everything_logged(raw_logs, caplog)


async def test_an_expired_token_is_not_logged_or_echoed(
    env: WriteEnv, raw_logs: list[Any], caplog: pytest.LogCaptureFixture
) -> None:
    args, token = await credit(env)
    env.clock.advance(3600)
    error = await env.err("issue_credit_note", args)
    assert error["details"].get("code") == "token_expired" or "expired" in error["message"]
    assert_clean(everything_logged(raw_logs, caplog), token)
    assert_clean(json.dumps(error), token)


async def test_a_replayed_token_is_not_logged_or_echoed(
    env: WriteEnv, raw_logs: list[Any], caplog: pytest.LogCaptureFixture
) -> None:
    args, token = await credit(env)
    await env.ok("issue_credit_note", args)
    replay = await env.credit_args(
        idem_key("m54d-replay"), eur("1150.00"), claim_id=args["claim_id"], token=token
    )
    error = await env.err("issue_credit_note", replay)
    assert "already used" in error["message"]
    assert_clean(everything_logged(raw_logs, caplog), token)
    assert_clean(json.dumps(error), token)


async def test_a_token_for_another_scope_is_not_logged_or_echoed(
    env: WriteEnv, raw_logs: list[Any], caplog: pytest.LogCaptureFixture
) -> None:
    args, token = await credit(env)
    args["idempotency_key"] = idem_key("m54d-other-key")
    error = await env.err("issue_credit_note", args)
    assert error["type"] == "Unauthorized"
    assert_clean(everything_logged(raw_logs, caplog), token)
    assert_clean(json.dumps(error), token)


async def test_control_the_capture_sees_what_code_logs(
    raw_logs: list[Any], caplog: pytest.LogCaptureFixture
) -> None:
    """Positive control: the capture is not vacuous."""
    from common.logging import get_logger

    get_logger("control").info("structlog line", note="marker-1")
    logging.getLogger("control").warning("stdlib line %s", "marker-2")
    text = everything_logged(raw_logs, caplog)
    assert "marker-1" in text and "marker-2" in text
