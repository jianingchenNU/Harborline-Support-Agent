# ruff: noqa: PT018
# ruff: noqa: F811
"""M6 gate round 1, finding F1: an approver's reply text in an ordinary written form, at the
decision API (real Postgres). The api uses the same extractor as the output guard
(`common.money_text`), so "we refund 1,500 euros" is `amount_mismatch` exactly like "EUR 1,500.00",
and a number that cannot be read beside a currency or percent word is `unreadable_amount`: 422
`reply_text_rejected` with the findings, nothing stored as approved (as test_m61_reply_text_pg.py).
The approved action of `env.request()` is a credit note of EUR 1,150.00.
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
        "We refund 1,500 euros to you.",
        "Wir erstatten 1.500,00 Euro.",
        "We refund 1500 eur.",
        "We refund 900 pounds sterling.",
        "We refund 1,500.00 US dollars.",
    ],
)
async def test_a_written_amount_nobody_approved_is_refused_422(env: Env, text: str) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    await add_draft(env, req)
    resp = await env.decide(sam, req.id, "approve", reply_text=text)
    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert body["error"] == "reply_text_rejected"
    assert [f["check"] for f in body["findings"]] == ["amount_mismatch"]
    await untouched(env, req)


@pytest.mark.parametrize(
    "text",
    [
        "We credit five percent of the invoice.",
        "We credit 1k euros to you.",
        "Wir gutschreiben zweihundert Euro.",
        "Le damos cinco por ciento.",
    ],
)
async def test_an_unreadable_amount_is_refused_422(env: Env, text: str) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    await add_draft(env, req)
    resp = await env.decide(sam, req.id, "approve", reply_text=text)
    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert body["error"] == "reply_text_rejected"
    assert "unreadable_amount" in [f["check"] for f in body["findings"]]
    assert all(text.split()[-1].strip(".") not in f["detail"] for f in body["findings"])
    await untouched(env, req)


async def test_the_approved_amount_written_in_words_is_accepted(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    await add_draft(env, req)
    text = "Hello Anna, we credit 1,150 euros for the damaged goods. Kind regards"
    resp = await env.decide(sam, req.id, "approve", reply_text=text)
    assert resp.status_code == 200, resp.text


ORDINARY = "Hello Anna, we invoice in euros and 12 out of 15 cartons are fine. Kind regards"


async def test_ordinary_text_with_currency_words_is_accepted(env: Env) -> None:
    """The quantities of the text come from the evidence of the run (M6 gate 3): the draft's
    snapshot holds goods quantities 12 and 15."""
    from fakes.number_evidence_builders import evidence, goods, money

    sam = await env.user(["supervisor"])
    req = await env.request()
    snap = evidence(facts=[money(115000), goods(12), goods(15)]).to_json()
    await add_draft(env, req, snapshot=snap)
    resp = await env.decide(sam, req.id, "approve", reply_text=ORDINARY)
    assert resp.status_code == 200, resp.text


async def test_the_same_text_without_those_quantities_in_the_evidence_is_a_422(env: Env) -> None:
    """The other direction: with the run's ordinary evidence (neither quantity) the numbers are
    untraced; the 422 names them and nothing is stored."""
    sam = await env.user(["supervisor"])
    req = await env.request()
    await add_draft(env, req)  # run_evidence(): holds neither 12 nor 15
    resp = await env.decide(sam, req.id, "approve", reply_text=ORDINARY)
    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert body["error"] == "reply_text_rejected"
    untraced = [f for f in body["findings"] if f["check"] == "untraced_number"]
    assert untraced and any("12" in f["detail"] or "15" in f["detail"] for f in untraced), body
    await untouched(env, req)
