# ruff: noqa: E501
"""M6 gate 3, owner ruling 2026-12-22: every recorded reply of all suites gives no finding of the
reply number check (the demo replies, with the evidence of their run, are in
tests/unit/agent/test_m6g4_reply_number_scope.py)."""

from __future__ import annotations

import importlib
from typing import Any

from test_m6g1_recorded_bodies_unchanged import GOLDEN, TEXTS

from fakes.lang import lang_of
from fakes.number_evidence_builders import findings


def mod(name: str) -> Any:
    return importlib.import_module(name)


def test_every_other_recorded_text_has_no_finding_of_the_number_check() -> None:
    """The 204 recorded texts of all suites (the golden file of the recorded-bodies test): the reader
    and the commitment check give no finding with evidence that holds the run's own numbers. (Only the
    demo replies above can be rebuilt with their stored evidence; the other result files store the
    final body, not the evidence.)"""
    from fakes import evidence_held

    for digest in sorted(GOLDEN):
        text = TEXTS[digest]
        assert mod("common.money_text").unreadable_amounts(text, lang=lang_of(text)) == [], digest
        assert mod("guards.output").unreadable_dates(text, lang=lang_of(text)) == [], digest
        fs = findings(text, evidence_held.evidence_of(text, verbatim=True))
        assert not fs, (digest, [x.detail for x in fs])
