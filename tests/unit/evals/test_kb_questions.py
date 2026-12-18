"""Invariants of the KB question set (M4.4), stated as properties of the files, not as counts.

Owner ruling 2026-12-18: "Enlarge the dev negatives ... at least 40 unanswerable in dev in
total, half near-misses, plus enough answerable ones to keep the mix." Closing ruling:
"Out-of-domain subset: 5 test questions cannot carry a 0.90 gate. ... the blind question
subagent writes more
out-of-domain questions ..., label-checked as before: test gets 25 more (30 in total), dev gets 16
more (25 in total). New ids are appended; existing ids and order stay."

So the test split has 175 questions: 30 out-of-domain (unanswerable, not near-miss) and the
rest as audited; dev has exactly 25 out-of-domain. The out-of-domain additions are outside the
answerable / near-miss mix. Only counts and field names are asserted; no question text is ever
printed (the test split is held out).
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

import pytest

from fakes.kb_cache import QUESTIONS_DIR, load_questions

FIELDS = {"id", "question", "lang", "typo", "answerable", "near_miss", "gold"}


def split_json() -> dict[str, Any]:
    return json.loads((QUESTIONS_DIR / "split.json").read_text("utf-8"))


def out_of_domain(split: str) -> list[dict[str, Any]]:
    return [q for q in load_questions(split) if not q["answerable"] and not q["near_miss"]]


def test_the_test_split_has_175_questions() -> None:
    assert len(load_questions("test")) == 175


def test_out_of_domain_subsets_are_30_in_test_and_25_in_dev() -> None:
    assert len(out_of_domain("test")) == 30
    assert len(out_of_domain("dev")) == 25


def test_dev_has_at_least_40_unanswerable_and_half_of_them_near_misses() -> None:
    dev = load_questions("dev")
    unanswerable = [q for q in dev if not q["answerable"]]
    assert len(unanswerable) >= 40
    near = [q for q in unanswerable if q["near_miss"]]
    assert 2 * len(near) >= len(unanswerable)


@pytest.mark.parametrize("split", ["dev", "test"])
def test_each_split_has_at_least_25_near_miss_unanswerable_questions(split: str) -> None:
    qs = load_questions(split)
    assert sum(1 for q in qs if not q["answerable"] and q["near_miss"]) >= 25


def test_dev_keeps_at_least_75_percent_answerable_among_answerable_and_near_miss() -> None:
    """The out-of-domain additions are outside the mix."""
    dev = load_questions("dev")
    answerable = sum(1 for q in dev if q["answerable"])
    near = sum(1 for q in dev if not q["answerable"] and q["near_miss"])
    assert answerable / (answerable + near) >= 0.75, (answerable, near)


def label_problems(q: dict[str, Any]) -> list[str]:
    """Problems of one question, as short codes (never question text: the test split is held
    out and a failing assertion must not print it)."""
    out: list[str] = []
    if set(q) != FIELDS:
        out.append("fields")
    if q["lang"] not in {"en", "de", "fr"}:
        out.append("lang")
    if not isinstance(q["typo"], bool):
        out.append("typo")
    if not q["question"].strip():
        out.append("empty")
    if q["answerable"] and (not q["gold"] or q["near_miss"]):
        out.append("answerable without gold, or flagged near-miss")
    if not q["answerable"] and q["gold"] != []:
        out.append("unanswerable with gold")
    return out


@pytest.mark.parametrize("split", ["dev", "test"])
def test_every_question_has_the_fields_and_consistent_labels(split: str) -> None:
    problems = {q["id"]: p for q in load_questions(split) if (p := label_problems(q))}
    assert not problems, problems


def test_ids_are_unique_across_both_splits() -> None:
    ids = [q["id"] for s in ("dev", "test") for q in load_questions(s)]
    assert len(ids) == len(set(ids))


def test_no_question_text_is_in_both_splits() -> None:
    dev = {q["question"] for q in load_questions("dev")}
    shared = [q["id"] for q in load_questions("test") if q["question"] in dev]
    assert not shared, shared


@pytest.mark.parametrize("split", ["dev", "test"])
def test_split_json_counts_equal_the_files(split: str) -> None:
    qs = load_questions(split)
    want = split_json()[split]
    assert want["total"] == len(qs)
    assert want["answerable"] == sum(1 for q in qs if q["answerable"])
    assert want["unanswerable"] == sum(1 for q in qs if not q["answerable"])
    assert want["answerable"] + want["unanswerable"] == len(qs)
    assert want["near_miss"] == sum(1 for q in qs if q["near_miss"])
    assert want["typo"] == sum(1 for q in qs if q["typo"])
    assert want["lang"] == dict(Counter(q["lang"] for q in qs))


def test_the_test_split_counts_add_up() -> None:
    qs = load_questions("test")
    n_answerable = sum(1 for q in qs if q["answerable"])
    n_unanswerable = sum(1 for q in qs if not q["answerable"])
    assert n_answerable + n_unanswerable == len(qs)
    assert n_answerable > 0
    assert n_unanswerable > 0
