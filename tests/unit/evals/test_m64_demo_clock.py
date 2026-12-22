# ruff: noqa: E501, PT018
"""M6.4 demo path under the fixed clock (first live demo recording, defects 1 to 3).

The api and commerce-mcp of the demo stack run on HARBORLINE_FIXED_NOW (2026-12-08T10:00:00Z, the
`clock` of evals/demo/cases.json). Whatever the host-side demo code signs, stamps or compares with
the real time meets that fixed clock and is refused or filtered out:

1. `WebhookPoster(api_url, secret, *, clock)` signs the timestamp header with the clock it is
   given (a required keyword returning an aware datetime). The api's check (+-300 s) is right and
   is pinned here with the REAL `GenericAdapter`: a posted demo email is accepted under the fixed
   clock, one signed with the real time is still refused.
2. `make demo` starts the stack with `--build` (images older than the checkout otherwise); the
   commerce-mcp recreate keeps `--no-deps --force-recreate`.
3. Other places where the real clock meets the fixed one: see the integration tests of
   test_m64_demo_tokens_pg.py (approval tokens) and the repeat-run rate limit below.
"""

from __future__ import annotations

import ast
import inspect
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from fakes.m64_env import EVALS, expand, makefile_recipes

SECRET = "demo-webhook-secret-for-tests"
FIXED = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)


class Captured:
    def __init__(self) -> None:
        self.content = b""
        self.headers: dict[str, str] = {}

    def post(self, url: str, *, content: bytes, headers: dict[str, str], timeout: float) -> Any:
        self.content, self.headers = content, dict(headers)

        class Response:
            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict[str, str]:
                return {"message_id": "m-1"}

        return Response()


def poster_class() -> Any:
    from evals.demo import driver

    return driver.WebhookPoster


def post_demo_email(monkeypatch: pytest.MonkeyPatch, poster: Any) -> Captured:
    import httpx

    from evals.demo.driver import load_cases

    seen = Captured()
    monkeypatch.setattr(httpx, "post", seen.post)
    poster(load_cases()[0])
    return seen


def real_verifier(clock: Any) -> Any:
    from api.inbound import GenericAdapter

    return GenericAdapter(SECRET, clock)


# --- 1. the poster signs with the clock it is given ---------------------------------------------
def test_the_poster_takes_the_clock_as_a_required_keyword() -> None:
    parameter = inspect.signature(poster_class().__init__).parameters.get("clock")
    assert parameter is not None, "WebhookPoster(api_url, secret, *, clock)"
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
    assert parameter.default is inspect.Parameter.empty, "required: no real-time default"
    with pytest.raises(TypeError):
        poster_class()("http://api", SECRET)


def test_a_posted_demo_email_is_accepted_by_the_real_verifier_under_the_fixed_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api.inbound import SIGNATURE_HEADER, TIMESTAMP_HEADER

    seen = post_demo_email(monkeypatch, poster_class()("http://api", SECRET, clock=lambda: FIXED))
    assert seen.headers[TIMESTAMP_HEADER] == str(int(FIXED.timestamp()))
    assert seen.headers[SIGNATURE_HEADER].startswith("v1=")
    verifier = real_verifier(lambda: FIXED)  # the api of the demo stack
    assert verifier.precheck(seen.headers) is True
    assert verifier.verify(seen.headers, seen.content) is True


def test_the_clock_is_read_at_each_post_and_not_at_construction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api.inbound import TIMESTAMP_HEADER

    now = [FIXED]
    poster = poster_class()("http://api", SECRET, clock=lambda: now[0])
    first = post_demo_email(monkeypatch, poster)
    now[0] = FIXED + timedelta(seconds=90)
    second = post_demo_email(monkeypatch, poster)
    assert int(second.headers[TIMESTAMP_HEADER]) - int(first.headers[TIMESTAMP_HEADER]) == 90


def test_a_request_signed_with_the_real_time_is_still_refused_under_the_fixed_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = datetime.now(UTC)
    assert abs((real - FIXED).total_seconds()) > 300, "the replay window is +-300 s"
    seen = post_demo_email(monkeypatch, poster_class()("http://api", SECRET, clock=lambda: real))
    verifier = real_verifier(lambda: FIXED)
    assert verifier.precheck(seen.headers) is False
    assert verifier.verify(seen.headers, seen.content) is False


def test_the_demo_clock_of_the_case_file_is_the_fixed_clock_of_make_demo() -> None:
    from evals.demo.record import demo_clock

    assert demo_clock() == FIXED
    assert "HARBORLINE_FIXED_NOW=2026-12-08T10:00:00Z" in "\n".join(
        expand("demo", makefile_recipes())
    )


# --- both users of the poster pass the demo clock --------------------------------------------------
def poster_calls(path: Path) -> list[ast.Call]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and getattr(n.func, "id", getattr(n.func, "attr", "")) == "WebhookPoster"
    ]


@pytest.mark.parametrize("module", ["driver.py", "record.py"])
def test_every_construction_of_the_poster_names_a_clock(module: str) -> None:
    calls = poster_calls(EVALS / "demo" / module)
    assert calls, f"{module} constructs a WebhookPoster"
    for call in calls:
        assert "clock" in {k.arg for k in call.keywords}, f"{module}:{call.lineno} has no clock="


def test_driver_main_posts_with_the_demo_clock(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import common.config as config
    from evals.demo import driver
    from evals.demo.record import demo_clock

    built: list[dict[str, Any]] = []

    class RecordingPoster:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            built.append({"args": args, **kwargs})

    class FakeSettings:
        email_webhook_secret = SecretStr(SECRET)
        database_url = SecretStr("postgresql+asyncpg://u:p@127.0.0.1:1/x")

    monkeypatch.setattr(driver, "WebhookPoster", RecordingPoster)
    monkeypatch.setattr(driver, "preflight", lambda cases, seed_dir: [])
    monkeypatch.setattr(driver, "current_fingerprint", lambda: "fp")
    monkeypatch.setattr(driver, "check_recorded", lambda path, fp: [])
    monkeypatch.setattr(driver, "run_demo", lambda cases, **kw: 0)
    monkeypatch.setattr(config, "get_settings", lambda: FakeSettings())
    # M6.4 (own database): main reads `select current_database()` first; the demo one passes
    monkeypatch.setattr(
        driver.DemoDatabase, "current_database", lambda self: "harborline_demo", raising=False
    )
    monkeypatch.setenv(driver.PAT_ENV, "hlpat_" + "A" * 43)
    assert driver.main([]) == 0
    capsys.readouterr()
    (call,) = built
    assert call["clock"]() == demo_clock() == FIXED


# --- 2. make demo builds the images ---------------------------------------------------------------
def test_the_up_that_starts_the_stack_builds_the_images() -> None:
    """M6.4 (own database): the first `up` now starts only the shared services (no image of
    ours); the `up` that starts api and worker on the demo database is the one that builds."""
    lines = expand("demo", makefile_recipes())
    ups = [x for x in lines if " up -d" in x]
    assert len(ups) >= 3, ups
    stack = next(
        x for x in ups if "HARBORLINE_DB_NAME=harborline_demo" in x and "--no-deps" not in x
    )
    recreate = next(x for x in ups if "--no-deps" in x)
    assert "--build" in stack.split(), "an image older than the checkout must not run"
    assert "--force-recreate" in recreate and "commerce-mcp" in recreate
    assert "--wait" in stack


# --- 3. a second and third demo run: the rate limit meets the fixed clock --------------------------
def test_a_demo_run_reports_senders_already_at_the_reply_rate_limit() -> None:
    """Replies are claimed at the run clock (`outbound_messages.claimed_at`), so under the fixed
    clock every earlier demo run is inside the 24 h window for ever: after `RATE_LIMIT` runs the
    senders of demo-1 and demo-2 get no automatic reply. The driver must say so before it posts
    (it deletes nothing): `rate_limit_problems(cases, recent)` lists the cases whose sender has
    `recent[sender] >= RATE_LIMIT` automatic replies in the window."""
    from agent.send_policy import RATE_LIMIT
    from evals.demo import driver

    rate_limit_problems: Any = getattr(driver, "rate_limit_problems")  # noqa: B009
    load_cases = driver.load_cases

    cases = load_cases()
    assert rate_limit_problems(cases, {}) == []
    sender = str(cases[0]["sender"]).lower()
    problems = rate_limit_problems(cases, {sender: RATE_LIMIT})
    assert problems and all(sender in p for p in problems)
    assert any("demo-1" in p for p in problems)
    assert rate_limit_problems(cases, {sender: RATE_LIMIT - 1}) == []
