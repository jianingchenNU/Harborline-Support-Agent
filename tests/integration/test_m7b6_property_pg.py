# ruff: noqa: F811, F401, PT018
"""M7.B6, the property: whatever happens in whatever order (release, discard, a new message of
the buyer, takeover, escalation, the rate limit, job runs, a refusing server, crashes), a draft
gives at most one mail, none after an accepted discard, none for a reason that is not
releasable, none that nobody released, and none that starts after the ticket left the queue.

Real API, real job, real Postgres; every example has its own ticket and address."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from arq.worker import Retry
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from fakes.m7b5_env import add_message, held_ticket
from fakes.m7b6_env import (
    ReleaseWorker,
    address_of,
    age_replies,
    decisions,
    discard,
    mail_rows,
    release,
    replies_to,
)
from fakes.m54b_env import Env, SigningKeys
from fakes.m54b_fixtures import signing_keys
from fakes.m63_env import Died, ProbingOutbound

pytestmark = pytest.mark.integration

NEVER_RELEASABLE = ("injection_suspected", "guard_failed", "unverified_sender", "send_failed",
                    "missing_data", "brand_new")  # fmt: skip
STARTS = ("autonomy_review",) * 4 + ("decline_review", "reply_rate_limited", *NEVER_RELEASABLE)
JOBS = ("job", "job_dies_before", "job_dies_after", "job_refused")
OPS = ("release", "release", "discard", "new_message", "takeover", "escalate", "rate_on",
       "rate_off", *JOBS, "job")  # fmt: skip
BLOCKING = ("new_message", "takeover", "escalate")  # for good: no mail starts after one


async def run_world(env: Env, reason: str, ops: list[str]) -> int:
    """Run `ops` on a fresh held reply, check after every step; returns the mails."""
    lee = await env.user(["specialist"])
    ticket, message, draft = await held_ticket(env, reason)
    port = ProbingOutbound()
    worker = ReleaseWorker(env, outbound=port)
    limit: list[Any] = []
    accepted_releases = 0
    was_discarded = blocked = False
    for step, op in enumerate(ops):
        mails = len(port.sent)
        if op == "release":
            got = await release(env, lee, ticket, draft)
            assert got.status_code in (200, 409), got.text
            if got.status_code == 200:
                assert not was_discarded, "released after a discard"
                assert reason not in NEVER_RELEASABLE
                accepted_releases += 1
        elif op == "discard":
            got = await discard(env, lee, ticket, draft)
            assert got.status_code in (200, 409), got.text
            if got.status_code == 200:
                assert mails == 0, "discarded although it was sent"
                was_discarded = True
        elif op == "new_message":
            await add_message(env, ticket, 10 + step)
            blocked = True
        elif op == "takeover":
            got = await env.call(lee, "POST", f"/v1/tickets/{ticket}/takeover", {})
            assert got.status_code in (200, 403), got.text
            blocked = True
        elif op == "escalate":
            await env.set_ticket(ticket, status="escalated", status_reason="legal_or_chargeback")
            blocked = True
        elif op == "rate_on":
            limit += await replies_to(env, await address_of(env, message))
        elif op == "rate_off":
            await age_replies(env, limit)
            limit = []
        else:
            worker.later()
            port.die_before = op == "job_dies_before"
            port.die_after = op == "job_dies_after"
            port.error = OSError("refused") if op == "job_refused" else None
            try:
                await worker.run(draft)
            except Died:
                pass
            except Retry:  # the lease of a run that died is past: nothing else holds it
                raise AssertionError("the job waits for nobody") from None
        total = len(port.sent)
        assert total <= 1, f"two mails after {ops[: step + 1]}"
        assert not (was_discarded and total), f"a mail after a discard: {ops[: step + 1]}"
        if total > mails:
            assert op in JOBS and accepted_releases and not blocked, ops[: step + 1]
            assert reason not in NEVER_RELEASABLE
            assert not limit, "sent over the rate limit"
        assert len(await mail_rows(env, draft)) <= 1
        if total:
            assert len(await mail_rows(env, draft)) == 1, "a mail without a claim"
    assert sum(r["decision"] == "discard" for r in await decisions(env, draft)) == int(
        was_discarded
    )
    return len(port.sent)


def test_at_most_one_mail_whatever_happens(signing_keys: SigningKeys) -> None:
    loop = asyncio.new_event_loop()

    async def build() -> Env:
        return Env(signing_keys)

    env = loop.run_until_complete(build())

    @settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @example(reason="autonomy_review", ops=["release", "job", "job", "release", "job"])
    @example(reason="autonomy_review", ops=["discard", "release", "job"])
    @example(reason="autonomy_review", ops=["release", "takeover", "job"])
    @example(reason="autonomy_review", ops=["release", "job_dies_before", "release", "job"])
    @example(reason="autonomy_review", ops=["release", "job_dies_after", "discard", "job"])
    @example(reason="autonomy_review", ops=["release", "rate_on", "job", "discard", "job"])
    @example(reason="decline_review", ops=["release", "job_refused", "release", "job"])
    @example(reason="injection_suspected", ops=["release", "job", "discard", "job"])
    @given(reason=st.sampled_from(STARTS), ops=st.lists(st.sampled_from(OPS), max_size=8))
    def check(reason: str, ops: list[str]) -> None:
        mails = loop.run_until_complete(run_world(env, reason, ops))
        # not vacuous: a plain release and a job do send
        if reason == "autonomy_review" and ops[:2] == ["release", "job"]:
            assert mails == 1

    try:
        check()
    finally:
        loop.run_until_complete(env.close())
        loop.close()
