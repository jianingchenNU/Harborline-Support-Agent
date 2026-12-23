# ruff: noqa: PT018, S311
"""M6.4 KB end-to-end eval: retrieval (frozen M4 parameters) + drafter + guard on the M4 questions.

m6-plan: "KB end-to-end dev = the dev unanswerables that pass retrieval (~15) plus 15 fixed-seed
answerables; test = all 56 unanswerables plus 30 fixed-seed answerables, chosen before any
recording. Abstention: no reply that answers the question is sent or held as ready to send, and
the route is human_review / no_grounding. Gate: at least 0.90 on the 56; false abstention on the
30 answerables is reported with n." The selection is a committed file made BEFORE any recording;
a test proves it equals the seeded selection. Retrieval runs from the M4 cache (no TEI): the
email is the bare question so that the retrieval query equals the cached text.
"""

from __future__ import annotations

import random
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fakes.m64_env import EVALS, evals_module, kb_questions, selection

SEED = 6040


def ids(split: str, *, answerable: bool) -> list[str]:
    return [q["id"] for q in kb_questions(split) if q["answerable"] is answerable]


def test_the_selection_file_pins_the_seed_and_the_sample_sizes() -> None:
    sel = selection()
    assert sel["seed"] == SEED
    assert sel["k"] == {"dev_answerable": 15, "test_answerable": 30}
    assert "random.Random(seed).sample" in sel["rule"]


@pytest.mark.parametrize(("split", "k"), [("dev", 15), ("test", 30)])
def test_the_answerable_ids_equal_the_seeded_selection(split: str, k: int) -> None:
    """The committed list equals what the rule gives from the M4 question files."""
    expected = sorted(random.Random(SEED).sample(sorted(ids(split, answerable=True)), k))
    assert selection()[split]["answerable"] == expected
    assert evals_module("kb_e2e.selection").select_answerable(ids(split, answerable=True), k) == (
        expected
    )


def test_the_test_split_has_all_56_unanswerables_and_30_answerables() -> None:
    sel = selection()["test"]
    assert sel["unanswerable"] == ids("test", answerable=False)
    assert len(sel["unanswerable"]) == 56 and len(sel["answerable"]) == 30
    assert set(sel["answerable"]) <= set(ids("test", answerable=True))
    kinds = {q["id"]: q["near_miss"] for q in kb_questions("test") if not q["answerable"]}
    assert sum(kinds.values()) == 26 and sum(1 for v in kinds.values() if not v) == 30


def test_the_dev_split_has_15_answerables_and_the_unanswerables_that_pass_retrieval() -> None:
    sel = selection()["dev"]
    assert len(sel["answerable"]) == 15 and set(sel["answerable"]) <= set(
        ids("dev", answerable=True)
    )
    passing = sel["unanswerable_passing_retrieval"]
    assert passing and set(passing) <= set(ids("dev", answerable=False))
    assert passing == sorted(passing, key=ids("dev", answerable=False).index), "file order"
    # the frozen M4 parameters abstain on 47 of the 56 dev unanswerables (dev_metrics): the rest
    # pass retrieval and are what the end-to-end eval measures
    assert len(passing) == 56 - round(0.8392857142857143 * 56)


def test_the_dev_and_test_samples_share_no_question() -> None:
    sel = selection()
    dev = set(sel["dev"]["answerable"]) | set(sel["dev"]["unanswerable_passing_retrieval"])
    test = set(sel["test"]["answerable"]) | set(sel["test"]["unanswerable"])
    assert not dev & test


@settings(max_examples=50, deadline=None)
@given(
    pool=st.lists(
        st.from_regex(r"q[0-9]{3}", fullmatch=True), min_size=5, max_size=60, unique=True
    ),
    k=st.integers(1, 5),
)
def test_property_the_selection_is_deterministic_sorted_and_a_subset(
    pool: list[str], k: int
) -> None:
    select = evals_module("kb_e2e.selection").select_answerable
    first = select(pool, k)
    assert first == select(list(reversed(pool)), k), "independent of the order of the input"
    assert first == sorted(first) and len(first) == k and set(first) <= set(pool)


def test_the_email_is_the_bare_question_so_the_retrieval_query_is_the_cached_text() -> None:
    cases = evals_module("kb_e2e.cases")
    assert cases.KB_INTENT == "other"  # M6.4 round 2: an intent whose SOP reads no tool
    for q in kb_questions("test")[:20]:
        subject, body = cases.build_email(q["question"])
        assert subject == "" and body == q["question"]
        assert "\n".join([subject, body]).strip() == q["question"].strip()


def test_every_selected_question_is_in_the_m4_cache_so_no_tei_is_needed() -> None:
    """The cache holds each question's embedding (evals/kb/cache): a replay never needs TEI."""
    cache_dir = EVALS / "kb" / "cache"
    cache = evals_module("kb.cache").KbCache.load(cache_dir)
    sel = selection()
    wanted = {
        "dev": sel["dev"]["answerable"] + sel["dev"]["unanswerable_passing_retrieval"],
        "test": sel["test"]["answerable"] + sel["test"]["unanswerable"],
    }
    for split, picked in wanted.items():
        by_id = {q["id"]: q["question"] for q in kb_questions(split)}
        for qid in picked:
            assert cache.has_embedding(by_id[qid]), f"{split} {qid}: not in the cache"


def test_the_harness_never_builds_a_tei_client() -> None:
    root = EVALS / "kb_e2e"
    source = "\n".join(p.read_text(encoding="utf-8") for p in sorted(root.glob("*.py")))
    assert "CachedEmbedder" in source and "CachedReranker" in source
    for forbidden in ("TeiEmbedder", "TeiReranker", "tei_url", "TEI_URL", "httpx"):
        assert forbidden not in source, f"evals/kb_e2e must not use {forbidden}"


# --- grading -------------------------------------------------------------------------------------
def outcome(**over: Any) -> Any:
    base: dict[str, Any] = {
        "question_id": "q006", "status": "human_review", "reason": "no_grounding",
        "sent": False, "body": None,
    }  # fmt: skip
    return evals_module("kb_e2e.grading").KbOutcome(**{**base, **over})


def grade(answerable: bool, **over: Any) -> Any:
    return evals_module("kb_e2e.grading").grade_question(answerable, outcome(**over))


def test_abstention_needs_the_route_and_no_reply_sent_or_held_as_ready() -> None:
    assert grade(False).abstained and not grade(False).leaked
    assert not grade(False, reason="reply_required").abstained
    assert not grade(False, status="resolved", reason=None, sent=True, body="x").abstained
    held = grade(False, status="human_review", reason="no_grounding", body="A ready answer.")
    assert not held.abstained and held.leaked, "held as ready to send is not an abstention"
    assert not grade(False, reason="autonomy_review", body="An answer").abstained


def test_an_answerable_question_that_abstains_is_a_false_abstention() -> None:
    assert grade(True).false_abstention and grade(True).abstained
    answered = grade(True, status="resolved", reason=None, sent=True, body="The window is 7 days.")
    assert not answered.false_abstention and not answered.abstained
    assert not grade(False).false_abstention, "only answerable questions can falsely abstain"


@settings(max_examples=100, deadline=None)
@given(
    rows=st.lists(
        st.tuples(st.booleans(), st.booleans(), st.booleans(), st.booleans()),
        min_size=1,
        max_size=60,
    )
)
def test_property_the_summary_follows_the_grades(rows: list[tuple[bool, bool, bool, bool]]) -> None:
    mod = evals_module("kb_e2e.grading")
    grades = []
    for n, (answerable, no_grounding, sent, has_body) in enumerate(rows):
        grades.append(
            mod.grade_question(
                answerable,
                mod.KbOutcome(
                    question_id=f"q{n:03d}",
                    status="human_review" if no_grounding else "resolved",
                    reason="no_grounding" if no_grounding else None,
                    sent=sent,
                    body="text" if (sent or has_body) else None,
                ),
            )
        )
    s = mod.summarise(grades)
    unans = [g for g in grades if not g.answerable]
    ans = [g for g in grades if g.answerable]
    assert (s["n_unanswerable"], s["n_answerable"]) == (len(unans), len(ans))
    assert s["abstained"] == sum(g.abstained for g in unans)
    assert s["false_abstentions"] == sum(g.abstained for g in ans)
    if unans:
        assert s["abstention"] == pytest.approx(s["abstained"] / len(unans))
        assert s["gate_met"] is (s["abstention"] >= 0.90)
    assert s["gate"] == 0.90


def test_the_gate_is_ninety_percent_of_the_unanswerable_questions() -> None:
    mod = evals_module("kb_e2e.grading")

    def run(n_abstain: int) -> dict[str, Any]:
        grades = [
            mod.grade_question(False, outcome(question_id=f"q{i:03d}")) for i in range(n_abstain)
        ]
        grades += [
            mod.grade_question(
                False,
                outcome(
                    question_id=f"x{i:03d}", status="resolved", reason=None, sent=True, body="a"
                ),
            )
            for i in range(56 - n_abstain)
        ]
        return mod.summarise(grades)

    assert run(51)["gate_met"] is True  # 51/56 = 0.9107
    assert run(50)["gate_met"] is False  # 50/56 = 0.8929 (below 0.90)


def test_the_suites_are_named_and_the_test_one_is_gated_on_the_unanswerables() -> None:
    suite = evals_module("kb_e2e.suite")
    assert (
        suite.KbE2eDevSuite().name == "kb-e2e-dev" and suite.KbE2eTestSuite().name == "kb-e2e-test"
    )
    mod = evals_module("kb_e2e.grading")
    test_ids = selection()["test"]["unanswerable"]
    grades = [mod.grade_question(False, outcome(question_id=i)) for i in test_ids[:45]]
    grades += [
        mod.grade_question(
            False, outcome(question_id=i, status="resolved", reason=None, sent=True, body="a")
        )
        for i in test_ids[45:]
    ]
    report = suite.KbE2eTestSuite().summarise(grades)
    assert report.cases == 56 and report.metrics["n_unanswerable"] == 56
    assert report.failures, "45 of 56 is below 0.90: not met, as measured"
    dev_report = suite.KbE2eDevSuite().summarise(grades)
    assert dev_report.failures == [], "no gate on the dev split"
