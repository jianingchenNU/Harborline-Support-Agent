# ruff: noqa: F811
"""M6 gate round 2, finding G2: at the decision API (real Postgres) an approver's text with a
digit beside a month name that cannot be read is 422 `reply_text_rejected` with the finding
`unreadable_date`; an amount in a form the one reader now reads (emphasis, "euro 960,00") is
`amount_mismatch` when nobody approved it; nothing is stored as approved
(as test_m6g1_reply_text_pg.py). The approved action of `env.request()` is EUR 1,150.00.
"""

from __future__ import annotations

import pytest
from test_m61_reply_text_pg import add_draft, untouched

from fakes.m54b_env import Env
from fakes.m54b_fixtures import env, signing_keys  # noqa: F401  (pytest fixtures)

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    "text",
    [
        "Hello Anna, your goods ship in January 2027. Kind regards",
        "Hello Anna, your goods ship 12-14 January. Kind regards",
        "Hello Anna, your goods ship on 31 February 2027. Kind regards",
    ],
)
async def test_an_unreadable_date_is_refused_422(env: Env, text: str) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    await add_draft(env, req)
    resp = await env.decide(sam, req.id, "approve", reply_text=text)
    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert body["error"] == "reply_text_rejected"
    assert "unreadable_date" in [f["check"] for f in body["findings"]]
    assert all("January" not in f["detail"] and "2027" not in f["detail"] for f in body["findings"])
    await untouched(env, req)


@pytest.mark.parametrize(
    "text",
    [
        "Hello Anna, we refund euro 960,00. Kind regards",
        "Hello Anna, we refund **960.00** EUR. Kind regards",
        "Hello Anna, we refund A$960.00. Kind regards",
        "Hello Anna, we refund 960-euro. Kind regards",
    ],
)
async def test_an_amount_in_an_emphasised_or_word_first_form_nobody_approved_is_refused_422(
    env: Env, text: str
) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    await add_draft(env, req)
    resp = await env.decide(sam, req.id, "approve", reply_text=text)
    assert resp.status_code == 422, resp.text
    assert [f["check"] for f in resp.json()["findings"]] == ["amount_mismatch"]
    await untouched(env, req)


async def test_the_approved_amount_in_an_emphasised_form_is_accepted(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    await add_draft(env, req)
    text = "Hello Anna, we credit **EUR** 1,150.00 for the damaged goods. Kind regards"
    resp = await env.decide(sam, req.id, "approve", reply_text=text)
    assert resp.status_code == 200, resp.text
