# ruff: noqa: E501
"""M6 gate round 3, U9: S4 also covers BUILDING the evidence. Digit strings over 18 characters are
skipped before int(), and any exception in `number_evidence_from` (draft_reply, guard_output, the API)
holds the reply or refuses the text; the run does not fail.

The inputs are those of red team 3 (c3.py), placed in the buyer's mail, in a KB text and in the
approver's text. Unit level; the mail path through the whole run is in
tests/integration/test_m6g3_u9_pg.py.
"""

from __future__ import annotations

from typing import Any

import pytest

from common.reply_numbers import (
    ReplyEvidence,
    commitment_number_findings,
    reply_evidence_from,
)
from fakes.redteam2_world import E0, both, detail

N = "9" * 4301
CRASH: dict[str, str] = {
    "range end": "Please send 5 to " + N + " cartons",
    "range days": "in 5 to " + N + " days",
    "partitive": "3 of the " + N + " cartons",
    "week": "week " + N,
    "dm": "12-" + N,
    "step": "Step " + N + ":",
    "sep": "5-" + N + " cartons",
    "label": "order " + N,
    "time": N + ":00",
    "ordinal": N + "th",
    "word range": "five to " + N + " cartons",
    "iso": "2026-99-99 in week 5",
    "nest": "5 von " * 2000,
    "range chain": "5 to " * 20000,
    "nul": "\x00 5 cartons",
    "surrogate": "\ud800 5 cartons",
    "pct": N + " %",
    "eur": "EUR " + N,
    "weight": "weighs " + N + " pounds",
    "wordchain": "twenty-" * 5000,
    "long digits": "ref " + "7" * 19,
    "18 digits": "ref " + "7" * 18,
}


@pytest.mark.parametrize("name", sorted(CRASH))
def test_u9_building_the_evidence_from_a_crash_input_does_not_raise(name: str) -> None:
    t = CRASH[name]
    for build in (
        lambda: reply_evidence_from(lang="en", buyer_texts=[t]),
        lambda: reply_evidence_from(lang="en", kb=[(t, "en")]),
        lambda: reply_evidence_from(lang="en", facts=[{"note": t, "description": t}]),
        lambda: reply_evidence_from(lang="en", facts=[{"x": t}], kb=[(t, "en")], buyer_texts=[t]),
    ):
        build()  # a ValueError, RecursionError or OverflowError here fails the run


@pytest.mark.parametrize("name", sorted(CRASH))
def test_u9_a_reply_text_built_on_a_crash_input_is_held_or_refused_never_an_exception(
    name: str,
) -> None:
    t = CRASH[name]
    ev = reply_evidence_from(lang="en", facts=[], kb=[(t, "en")], buyer_texts=[t])
    assert isinstance(commitment_number_findings("We will refund 5.", ev, lang="en"), list)
    a, b = both("We will refund 5.", **{**E0, "buyer": (t,), "kbt": [t]})
    assert isinstance(a, list)
    assert isinstance(b, list)


@pytest.mark.parametrize("name", sorted(CRASH))
def test_u9_a_crash_input_in_a_tool_text_holds_the_reply(name: str) -> None:
    """Whatever the tool texts hold, the check answers (findings) or the caller holds the reply."""
    from fakes import real_tools as rt

    order = rt.order(consignee=CRASH[name][:200])
    a, b = both("Your order was delivered.", tools=[order, rt.profile("b")])
    assert isinstance(a, list)
    assert isinstance(b, list)


def test_u9_an_18_digit_string_is_read_and_a_19_digit_string_is_a_finding_not_an_int() -> None:
    # CHANGED (owner ruling 2026-12-22): the sentence is a commitment sentence now, the only place a
    # bare digit string is checked; the assertion is unchanged
    ev = reply_evidence_from(lang="en")
    fs = commitment_number_findings("We will refund 7777777777777777777.", ev, lang="en")
    assert fs, "a digit string over 18 characters is a finding, never int()"
    assert all("Error" not in detail(f) for f in fs)


def test_u9_the_check_that_raises_is_reported_as_a_finding_not_an_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If building the evidence raises, the API answers 422-style findings and the drafter holds."""
    import api.approvals.service as svc

    def boom(*_a: Any, **_k: Any) -> Any:
        raise RecursionError

    monkeypatch.setattr(ReplyEvidence, "from_json", boom)
    out = svc.reply_text_findings(
        "We will refund EUR 5.00.", [], language="en", evidence_snapshot={"x": 1}
    )
    assert out, "a snapshot that cannot be read refuses the text"
