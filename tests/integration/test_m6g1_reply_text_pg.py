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
from test_m61_reply_text_pg import add_draft, drafts, untouched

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


@pytest.mark.parametrize(
    ("text", "language"),
    [
        ("Wir gutschreiben zweihundert Euro.", "de"),
    ],
)
async def test_an_unreadable_amount_in_the_language_of_the_draft_is_refused_422(
    env: Env, text: str, language: str
) -> None:
    """I4 (owner ruling 2026-12-22): in a German or Spanish draft the sentence is read by that
    language's lexicon, so the unreadable amount is held."""
    sam = await env.user(["supervisor"])
    req = await env.request()
    await add_draft(env, req, language=language)
    resp = await env.decide(sam, req.id, "approve", reply_text=text)
    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert body["error"] == "reply_text_rejected"
    assert "unreadable_amount" in [f["check"] for f in body["findings"]]
    await untouched(env, req)


@pytest.mark.parametrize("text", ["Wir gutschreiben zweihundert Euro."])
async def test_a_sentence_of_another_language_in_an_english_draft_is_a_wrong_language_422(
    env: Env, text: str
) -> None:
    """I4: in an English draft the same sentences are words of another language, never numbers:
    the finding is the language check's."""
    sam = await env.user(["supervisor"])
    req = await env.request()
    await add_draft(env, req)
    resp = await env.decide(sam, req.id, "approve", reply_text=text)
    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert body["error"] == "reply_text_rejected"
    assert "wrong_language" in [f["check"] for f in body["findings"]]
    await untouched(env, req)


@pytest.mark.parametrize(
    ("language", "check"), [("es", "unreadable_amount"), ("en", "wrong_language")]
)
async def test_what_the_reader_does_not_call_a_promise_only_warns(
    env: Env, language: str, check: str
) -> None:
    """M7b.2 (owner decision 2026-12-23): refused before; the warning is kept with the text."""
    sam = await env.user(["supervisor"])
    req = await env.request()
    await add_draft(env, req, language=language)
    text = "Le damos cinco por ciento."
    resp = await env.decide(sam, req.id, "approve", reply_text=text)
    assert resp.status_code == 200, resp.text
    assert check in [f["check"] for f in (await drafts(env, req))[-1]["findings"]]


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


async def test_the_same_text_with_amounts_the_evidence_lacks_is_a_422(env: Env) -> None:
    """The other direction (I5): the same sentence with amounts, and the run's ordinary evidence
    (EUR 1,150.00 only) holds neither; the 422 names them and nothing is stored."""
    sam = await env.user(["supervisor"])
    req = await env.request()
    await add_draft(env, req)
    text = "Hello Anna, we invoice in euros and credit EUR 12.00 of EUR 15.00. Kind regards"
    resp = await env.decide(sam, req.id, "approve", reply_text=text)
    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert body["error"] == "reply_text_rejected"
    bad = [f for f in body["findings"] if f["check"] == "amount_mismatch"]
    assert bad and any("12.00" in f["detail"] or "15.00" in f["detail"] for f in bad), body
    await untouched(env, req)
