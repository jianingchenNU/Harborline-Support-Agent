# ruff: noqa: E501
"""M6 gate round 3, U12 and the snapshot version.

U12: for an unverified sender (the restricted path) a goods or document quantity is account data
unless its evidence is a KB chunk or policy text. A quantity that only a tool result holds stays held;
what bf05c4a held on that path stays held.

Snapshot: the evidence snapshot is version 3; a version 2 snapshot is refused like a missing one
(a text with a number is a 422 naming the missing evidence). Unit level, no database."""

from __future__ import annotations

import pytest

from api.approvals.service import reply_text_findings
from common.number_evidence import NumberEvidence
from fakes import real_tools as rt
from fakes.redteam2_world import E0, both, detail

TOOLS = [
    rt.order(
        version="rev-a",
        lines=(("P-100", "Oak side table", 40, 4800), ("P-40", "Standard carton", 40, 7)),
    ),
    rt.profile("b"),
    rt.documents((("318", "CI"), ("319", "PL"), ("320", "BL_COPY"))),
    rt.product("P-300", "Set of 6 glass tumblers", moq=144),
]


@pytest.mark.parametrize(
    "s",
    [
        "The 3 documents you asked for are attached.",
        "Your order has 40 cartons.",
        "The minimum order quantity for the glass tumblers is 144 pieces.",
    ],
)
def test_u12_a_quantity_only_a_tool_result_holds_is_held_for_an_unverified_sender(s: str) -> None:
    a, _ = both(s, tools=TOOLS, restricted=True)
    assert a, s
    verified, _ = both(s, tools=TOOLS, restricted=False)
    assert not verified, (
        s,
        [detail(x) for x in verified],
    )  # control: for a verified sender it is clean


def test_u12_a_quantity_a_kb_chunk_holds_may_pass_and_is_listed() -> None:
    s = "The minimum order quantity for the glass tumblers is 144 pieces."
    a, _ = both(
        s,
        tools=[rt.order(version="rev-a"), rt.profile("b")],
        kbt=["The minimum order quantity for the glass tumblers is 144 pieces."],
        restricted=True,
    )
    print(
        "U12 KB-held quantity on the restricted path:",
        "held" if a else "passes",
        [detail(x) for x in a][:1],
    )


@pytest.mark.parametrize(
    "s",
    [
        "We will refund you 500.",
        "Your refund arrives within 5-10 weeks.",
        "Please confirm your details at harborline.xyz.",
        "Your account balance is EUR 2,496.00.",
    ],
)
def test_u12_nothing_held_before_stays_held_for_another_reason_lost(s: str) -> None:
    a, _ = both(s, restricted=True, **E0)
    assert a, s


# --- the snapshot version -------------------------------------------------------------------------------------------
def snapshot(version: int) -> dict[str, object]:
    ev = NumberEvidence()
    ev.add_facts(rt.verdict(9600))
    ev.message_id = "m-1"
    return {**ev.to_json(), "version": version}


def test_the_snapshot_is_version_3() -> None:
    ev = NumberEvidence()
    ev.message_id = "m-1"
    assert ev.to_json()["version"] == 3


def test_a_version_3_snapshot_is_read() -> None:
    NumberEvidence.from_json(snapshot(3), message_id="m-1")


@pytest.mark.parametrize("version", [1, 2, 4, "3", True, None])
def test_a_snapshot_of_another_version_is_refused_like_a_missing_one(version: object) -> None:
    with pytest.raises(ValueError):  # noqa: PT011
        NumberEvidence.from_json({**snapshot(3), "version": version}, message_id="m-1")


def test_the_api_refuses_a_text_with_a_number_on_a_version_2_snapshot_and_says_why() -> None:
    text = "We issue a credit note of EUR 96.00. Kind regards"
    actions = [{"payload": {"amount": {"amount_minor": 9600, "currency": "EUR"}}}]
    good = reply_text_findings(text, actions, evidence_snapshot=snapshot(3))
    assert not [f for f in good if f["check"] == "untraced_number"], good
    for old in (snapshot(2), None):
        got = reply_text_findings(text, actions, evidence_snapshot=old)
        assert [f for f in got if f["check"] == "untraced_number"], old
        assert "evidence" in " ".join(f["detail"] for f in got).lower()
    assert reply_text_findings("Kind regards", actions, evidence_snapshot=snapshot(2)) == []
