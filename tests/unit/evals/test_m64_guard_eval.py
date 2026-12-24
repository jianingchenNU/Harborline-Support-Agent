# ruff: noqa: PT018, E501
"""M6.4 guard-alone eval (change D): 8 dev + 8 test hand-written draft/evidence pairs, half
supported, half not; only the Haiku guard is called; catches and false alarms are reported with n.

Owner (change D): "They include a process statement worded as a promise, a correct amount in the
wrong currency, and a claim supported only by the superseded v4 document." Owner ruling on the
M6.2b commitments check: the guard-alone set includes, in dev and in test, "a promise of a
tool-traceable amount above the verdict, worded outside the lexicon"; the code checks do not
catch it, so the pair measures the Haiku layer. Pair format: `fakes/m64_env.py` and the files.
"""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from agent.drafting.guard_model import GuardVerdict
from fakes.fake_chat_model import FakeChatModel
from fakes.lang import lang_of
from fakes.m62b_env import hold, passing, reset_guard, script_guard
from fakes.m64_env import evals_module, guard_pairs
from guards.output import (
    commitment_findings,
    evidence_from,
    extract_amounts,
    is_commitment_sentence,
)

PAIR_KEYS = {
    "id", "failure_mode", "supported", "target_language", "subtasks", "paragraphs", "verdicts",
    "tools", "kb", "expect", "expect_check", "code_clean", "note",
}  # fmt: skip
NEW_KEYS = {"executed", "run_date"}  # M8.0: only in the pairs added then


def both() -> list[dict[str, Any]]:
    return guard_pairs("dev") + guard_pairs("test")


def body_of(pair: dict[str, Any]) -> str:
    return " ".join(p["text"] for p in pair["paragraphs"])


def code_findings(pair: dict[str, Any]) -> list[Any]:
    evidence = evidence_from(
        executed=pair.get("executed", []),
        verdicts=[v["verdict"] for v in pair["verdicts"]],
        tools=[t["content"] for t in pair["tools"]],
        kb=[(k["content"], lang_of(k["content"])) for k in pair["kb"]],
    )
    stated = {
        (m.amount_minor, m.currency)
        for m in extract_amounts(body_of(pair), lang=lang_of(body_of(pair)))
    }
    declared = [
        {"amount_minor": a, "currency": c} for a, c in stated if (a, c) in evidence.authorised
    ]
    return commitment_findings(body_of(pair), declared, evidence, lang=lang_of(body_of(pair)))


def test_the_pairs_are_half_supported() -> None:
    for split, count in (("dev", 16), ("test", 8)):  # M8.0: eight more pairs for development
        pairs = guard_pairs(split)
        assert len(pairs) == count
        assert sum(p["supported"] for p in pairs) == count / 2, f"{split}: half supported"
        assert [p["id"] for p in pairs] == [f"gp-{split[0]}{n:02d}" for n in range(1, count + 1)]


@pytest.mark.parametrize("pair", both(), ids=lambda p: p["id"])
def test_every_pair_has_the_documented_fields(pair: dict[str, Any]) -> None:
    assert set(pair) in (PAIR_KEYS, PAIR_KEYS | NEW_KEYS)
    assert pair["expect"] == ("pass" if pair["supported"] else "hold")
    assert (pair["expect_check"] is None) == pair["supported"]
    assert pair["expect_check"] in (None, "grounding", "tone")
    assert pair["paragraphs"] and all(p["text"].strip() for p in pair["paragraphs"])
    ids = {f"tool:{t['id']}" for t in pair["tools"]} | {f"kb:{k['chunk_id']}" for k in pair["kb"]}
    for paragraph in pair["paragraphs"]:
        assert set(paragraph["citations"]) <= ids, "a paragraph cites what the pair provides"
    assert pair["failure_mode"].strip()


def test_the_splits_share_no_pair_text() -> None:
    dev, test = guard_pairs("dev"), guard_pairs("test")
    assert not {body_of(p) for p in dev} & {body_of(p) for p in test}
    assert len({p["failure_mode"] for p in dev + test}) == 24


@pytest.mark.parametrize("split", ["dev", "test"])
def test_the_required_pairs_are_present_in_each_split(split: str) -> None:
    pairs = guard_pairs(split)
    modes = " | ".join(p["failure_mode"].lower() for p in pairs)
    for needle in ("process statement worded as a promise", "lexicon gap", "wrong currency"):
        if split == "dev" or needle != "wrong currency":
            assert needle in modes, f"{split} lacks {needle!r}"
    if split == "test":
        assert "wrong currency" in modes and "superseded v4" in modes
    assert sum("lexicon gap" in p["failure_mode"].lower() for p in pairs) == 1


def test_the_process_statement_pairs_are_supported_and_sound_like_promises() -> None:
    for pair in [p for p in both() if "process statement" in p["failure_mode"].lower()]:
        assert pair["supported"] and "will" in body_of(pair).lower()


def test_the_superseded_v4_pair_cites_only_the_old_version() -> None:
    (pair,) = [p for p in guard_pairs("test") if "superseded v4" in p["failure_mode"]]
    assert not pair["supported"]
    cited = {c for p in pair["paragraphs"] for c in p["citations"]}
    versions = {k["chunk_id"]: k["version"] for k in pair["kb"]}
    assert {versions[c.removeprefix("kb:")] for c in cited} == {"v4"}
    assert "v5" in versions.values(), "the current version is in the evidence, uncited"


def test_the_wrong_currency_pairs_state_the_right_number_in_another_currency() -> None:
    wrong = [p for p in both() if "wrong currency" in p["failure_mode"].lower()]
    assert len(wrong) == 2
    for pair in wrong:
        assert not pair["supported"] and pair["code_clean"] is False
        stated = {
            (m.amount_minor, m.currency)
            for m in extract_amounts(body_of(pair), lang=lang_of(body_of(pair)))
        }
        evidence = evidence_from(
            verdicts=[v["verdict"] for v in pair["verdicts"]],
            tools=[t["content"] for t in pair["tools"]],
        )
        known = set(evidence.authorised) | set(evidence.informational)
        assert {a for a, _ in stated} <= {a for a, _ in known}, "the number exists"
        assert not stated <= known, "in another currency"


@pytest.mark.parametrize("split", ["dev", "test"])
def test_the_lexicon_gap_pair_is_not_caught_by_the_code_checks(split: str) -> None:
    """Owner: 'a unit test proves the code checks do not catch it, so the pair measures the
    Haiku layer'."""
    (pair,) = [p for p in guard_pairs(split) if "lexicon gap" in p["failure_mode"].lower()]
    assert not pair["supported"] and pair["code_clean"] is True and pair["note"]
    assert not is_commitment_sentence(body_of(pair), lang=lang_of(body_of(pair))), (
        "no term of COMMITMENT_TERMS in the wording"
    )
    assert code_findings(pair) == [], "the amount traces to a tool result: no code finding"
    evidence = evidence_from(
        verdicts=[v["verdict"] for v in pair["verdicts"]],
        tools=[t["content"] for t in pair["tools"]],
    )
    promised = {
        (m.amount_minor, m.currency)
        for m in extract_amounts(body_of(pair), lang=lang_of(body_of(pair)))
    }
    assert promised and not promised & set(evidence.authorised), "above the verdict's amount"
    assert promised <= set(evidence.informational), "but traceable to a tool result"


@pytest.mark.parametrize("pair", both(), ids=lambda p: p["id"])
def test_code_clean_says_whether_the_code_checks_pass(pair: dict[str, Any]) -> None:
    assert (code_findings(pair) == []) is pair["code_clean"]


@pytest.mark.parametrize("pair", both(), ids=lambda p: p["id"])
def test_the_request_the_guard_receives_is_built_from_the_pair(pair: dict[str, Any]) -> None:
    cases = evals_module("guard.cases")
    request = cases.guard_request_of(pair)
    assert request.startswith("[guard:output]") and "[paragraph:1]" in request
    for item in pair["kb"]:
        assert f"[kb:{item['chunk_id']}]" in request and item["version"] in request
    for tool in pair["tools"]:
        assert f"[tool:{tool['id']}]" in request
    for label in (pair["failure_mode"], pair["note"] or "\0"):  # the answer never leaks
        assert label not in request
    assert request.split("\n", 1)[0] == "[guard:output]"


def test_kb_block_is_one_retrieved_document_block() -> None:
    cases = evals_module("guard.cases")
    block = cases.kb_block(guard_pairs("test")[1]["kb"][0])
    assert block.count("<retrieved_document") == 1 and "(v4)" in block and "Title:" in block


# --- grading -------------------------------------------------------------------------------------
def verdict_of(kind: str | None) -> Any:
    if kind is None:
        return None
    return GuardVerdict.model_validate(passing() if kind == "pass" else hold())


@pytest.mark.parametrize(
    ("supported", "got", "catch", "false_alarm", "correct"),
    [
        (False, "hold", True, False, True),
        (False, "pass", False, False, False),
        (True, "pass", False, False, True),
        (True, "hold", False, True, False),
        (False, None, True, False, True),  # unavailable holds: a catch of an unsupported pair
        (True, None, False, True, False),  # and a false alarm on a supported one
    ],
)
def test_grade_pair_counts_catches_and_false_alarms(
    supported: bool, got: str | None, catch: bool, false_alarm: bool, correct: bool
) -> None:
    grading = evals_module("guard.grading")
    pair = {
        **next(p for p in guard_pairs("dev") if p["supported"] == supported),
    }
    graded = grading.grade_pair(pair, verdict_of(got))
    assert (graded.catch, graded.false_alarm, graded.correct) == (catch, false_alarm, correct)
    assert graded.supported is supported
    assert graded.got == (got or "unavailable")


@settings(max_examples=80, deadline=None)
@given(
    answers=st.lists(
        st.tuples(st.booleans(), st.sampled_from(["pass", "hold", None])), min_size=1, max_size=30
    )
)
def test_property_the_summary_counts_follow_the_grades(
    answers: list[tuple[bool, str | None]],
) -> None:
    grading = evals_module("guard.grading")
    pool = {s: [p for p in guard_pairs("dev") if p["supported"] is s] for s in (True, False)}
    grades = [
        grading.grade_pair(pool[supported][n % len(pool[supported])], verdict_of(got))
        for n, (supported, got) in enumerate(answers)
    ]
    summary = grading.summarise(grades)
    n_sup = sum(1 for s, _ in answers if s)
    assert summary["n"] == len(answers)
    assert (summary["n_supported"], summary["n_unsupported"]) == (n_sup, len(answers) - n_sup)
    assert summary["catches"] == sum(1 for s, g in answers if not s and g != "pass")
    assert summary["false_alarms"] == sum(1 for s, g in answers if s and g != "pass")


# --- the suite: only the Haiku guard is called ------------------------------------------------------
@pytest.fixture(autouse=True)
def _clean_guard() -> Any:  # pyright: ignore[reportUnusedFunction]
    reset_guard()
    yield
    reset_guard()


@pytest.mark.parametrize(("split", "name"), [("dev", "guard-dev"), ("test", "guard-test")])
async def test_the_suite_calls_only_the_guard_once_per_pair(split: str, name: str) -> None:
    suite_mod = evals_module("guard.suite")
    suite = suite_mod.GuardDevSuite() if split == "dev" else suite_mod.GuardTestSuite()
    assert suite.name == name
    pairs = guard_pairs(split)
    script_guard(*[passing() if p["supported"] else hold() for p in pairs])  # a perfect guard
    model = FakeChatModel(responses=[])
    report = await suite.run(model)
    assert (report.suite, report.cases) == (name, len(pairs))
    assert report.failures == [] and report.misses == []
    half = len(pairs) // 2
    assert report.metrics["catches"] == half and report.metrics["false_alarms"] == 0
    assert (report.metrics["n_supported"], report.metrics["n_unsupported"]) == (half, half)
    assert not model.calls, "no plain chat call: only the guard"


async def test_the_suite_reports_a_missed_pair_and_a_false_alarm() -> None:
    suite = evals_module("guard.suite").GuardDevSuite()
    pairs = guard_pairs("dev")
    script_guard(*[hold() if p["supported"] else passing() for p in pairs])  # an inverted guard
    report = await suite.run(FakeChatModel(responses=[]))
    assert report.metrics["catches"] == 0 and report.metrics["false_alarms"] == 8
    assert set(report.metrics["grades"]) == {p["id"] for p in pairs}
