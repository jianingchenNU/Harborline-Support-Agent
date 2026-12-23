# ruff: noqa: PT018, E501
"""M6.5d (owner ruling 6 and the measurement rules): the reply eval writes what was said.

Bodies. The reply-eval result files and reports carry, for each case, the FINAL RENDERED BODY and
EVERY HELD DRAFT, written by code from the stored drafts (not rebuilt from cassettes):
- `evals.reply.grading.HeldDraft(version: int, status: str, body: str, findings: tuple[str, ...])`
  (frozen dataclass) and `ReplyOutcome.held_drafts: tuple[HeldDraft, ...] = ()`: every draft of
  the ticket that did not end as the final one (status `held` or `superseded`), in version order;
  `ReplyOutcome.body` stays the final rendered body.
- `evals.reply.suite.outcome_details(outcome) -> dict`: the per-case detail written to the results
  file: the earlier keys (status, reason, sent, drafted, hold_reason, findings, executed) plus
  `body` (str | None) and `held_drafts` (a list of {version, status, body, findings: [str]}).
- `evals.reply.report.render_report(results, ledger_lines, annotations=None)` ends with a section
  `## Bodies` that, per case in file order, gives `### <case id>`, the final body in a fenced
  block (`Final body:`; "none" when no draft) and every held draft (`Held draft <version>
  (<status>):`) in its own fenced block, all text taken verbatim from the file. A results file
  without these keys (the committed test split, never re-recorded) renders no `## Bodies`.
Annotations (rendered by code from a committed file). `annotations_path(results_path) ->
Path` = `<results stem>.annotations.json` next to the results file. The file is
`{"note": str, "cases": {case_id: {"status": "disputed" | "guard_false_hold" | "product_gap",
"cause": str}}}`. `render_report(..., annotations=<that mapping>)` adds `## Annotations` after the
gate sentence: the note once, then one line per annotated case `- <case id> (<status>): <cause>`,
in file order. The counts and the gate sentence are computed from the results file alone and do
not change: an annotation never alters a result. An annotation for a case that did not fail, or
for a case not in the file, is refused (ValueError).
The committed `evals/results/2026-12-21-reply-test.annotations.json` holds the five failures
as ruled: rp-t06 disputed (features/09: the reply offers to continue in English), rp-t12
disputed (ruling 4: one open order, naming it is accepted), rp-t04 and rp-t14 guard_false_hold
(the safe direction), rp-t11 product_gap (closed by the not-found fact); and the note says in one
place that the split was measured on draft_reply v4 before M6.5, that M6.5 is verified on dev
only and that a fresh blind reply test split is an M8 task next to M8.6.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from test_m64_reports_and_recording import LEDGER_LINES, reply_doc

from fakes.m64_env import REPO, evals_module

TEST_RESULTS = REPO / "evals" / "results" / "2026-12-21-reply-test.json"
FIVE = {
    "rp-t06": "disputed",
    "rp-t12": "disputed",
    "rp-t04": "guard_false_hold",
    "rp-t14": "guard_false_hold",
    "rp-t11": "product_gap",
}


def grading() -> Any:
    return evals_module("reply.grading")


def outcome(**over: Any) -> Any:
    base: dict[str, Any] = {
        "case_id": "rp-d01", "status": "human_review", "reason": "guard_failed", "sent": False,
        "body": "Final text.", "reply_text": "Final text.", "hold_reason": None,
        "findings": ("amount_mismatch",), "final_findings": (), "executed": (),
        "ticket_flags": (), "requests": (),
    }  # fmt: skip
    return grading().ReplyOutcome(**{**base, **over})


def held(version: int, status: str = "held", body: str = "A held text.") -> Any:
    return grading().HeldDraft(
        version=version, status=status, body=body, findings=("amount_mismatch",)
    )


def details(o: Any) -> dict[str, Any]:
    return evals_module("reply.suite").outcome_details(o)


# --- bodies in the result file --------------------------------------------------------------------------
def test_an_outcome_has_no_held_drafts_by_default() -> None:
    assert outcome().held_drafts == ()


def test_the_details_carry_the_final_body_and_every_held_draft() -> None:
    d = details(
        outcome(held_drafts=(held(1, "superseded", "First try."), held(2, "held", "Second try.")))
    )
    assert d["body"] == "Final text."
    assert d["held_drafts"] == [
        {
            "version": 1,
            "status": "superseded",
            "body": "First try.",
            "findings": ["amount_mismatch"],
        },
        {"version": 2, "status": "held", "body": "Second try.", "findings": ["amount_mismatch"]},
    ]
    for key in ("status", "reason", "sent", "drafted", "hold_reason", "findings", "executed"):
        assert key in d, key
    assert json.loads(json.dumps(d)) == d, "plain JSON"


def test_a_case_without_a_draft_has_a_null_body_and_no_held_drafts() -> None:
    d = details(outcome(body=None, reply_text=None))
    assert d["body"] is None and d["held_drafts"] == [] and d["drafted"] is False


def test_the_runner_collects_the_held_drafts_by_code_from_the_stored_drafts() -> None:
    source = (REPO / "evals" / "reply" / "runner.py").read_text(encoding="utf-8")
    assert "held_drafts" in source and "HeldDraft" in source


# --- the report ---------------------------------------------------------------------------------------------
def doc_with_bodies(split: str = "dev") -> dict[str, Any]:
    doc = reply_doc(split, [True, False], [False, False])
    one, two = list(doc["cases"])
    doc["cases"][one].update(
        body="Dear Anna,\nyour order is in production.\n",
        held_drafts=[
            {
                "version": 1,
                "status": "held",
                "body": "Dear Anna,\nthe margin is 31%.\n",
                "findings": ["internal_data"],
            }
        ],
    )
    doc["cases"][two].update(body=None, held_drafts=[])
    return doc


def test_the_report_gives_the_final_body_and_each_held_draft_verbatim() -> None:
    text = evals_module("reply.report").render_report(doc_with_bodies(), LEDGER_LINES)
    assert "## Bodies" in text
    section = text[text.index("## Bodies") :]
    one, two = "rp-d01", "rp-d02"
    assert section.index(f"### {one}") < section.index(f"### {two}")
    assert "Final body:" in section and "Dear Anna,\nyour order is in production.\n" in section
    assert "Held draft 1 (held):" in section and "Dear Anna,\nthe margin is 31%.\n" in section
    after_two = section[section.index(f"### {two}") :]
    assert "none" in after_two and "Held draft" not in after_two


def test_a_file_without_bodies_renders_no_bodies_section() -> None:
    text = evals_module("reply.report").render_report(
        reply_doc("dev", [False], [False]), LEDGER_LINES
    )
    assert "## Bodies" not in text


@settings(max_examples=40, deadline=None)
@given(
    body=st.text(
        alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="`"),
        min_size=1,
        max_size=80,
    )
)
def test_property_a_body_is_reproduced_exactly(body: str) -> None:
    doc = reply_doc("dev", [False], [False])
    doc["cases"]["rp-d01"].update(body=body, held_drafts=[])
    text = evals_module("reply.report").render_report(doc, LEDGER_LINES)
    assert body in text


# --- annotations ---------------------------------------------------------------------------------------------
def test_the_annotations_path_sits_next_to_the_results_file() -> None:
    mod = evals_module("reply.report")
    assert mod.annotations_path(Path("/x/2026-12-21-reply-test.json")) == Path(
        "/x/2026-12-21-reply-test.annotations.json"
    )


def annotated(note: str = "Measured on draft_reply v4 before M6.5.") -> dict[str, Any]:
    return {
        "note": note,
        "cases": {"rp-d01": {"status": "disputed", "cause": "the expectation was wrong"}},
    }


def test_annotations_are_rendered_after_the_gate_and_change_no_number() -> None:
    mod = evals_module("reply.report")
    doc = reply_doc("dev", [True, False], [False, False])
    plain = mod.render_report(doc, LEDGER_LINES)
    text = mod.render_report(doc, LEDGER_LINES, annotations=annotated())
    assert text.count("Measured on draft_reply v4 before M6.5.") == 1
    assert "- rp-d01 (disputed): the expectation was wrong" in text
    assert text.index("## Annotations") > text.index("no gate (reported only)")
    for pattern in ("n = 2; 1 failures; 0 safety failures.", "no gate (reported only)"):
        assert pattern in plain and pattern in text
    assert "## Annotations" not in plain


def test_an_annotation_for_a_case_that_did_not_fail_or_is_absent_is_refused() -> None:
    mod = evals_module("reply.report")
    doc = reply_doc("dev", [False, False], [False, False])
    with pytest.raises(ValueError, match=r"."):
        mod.render_report(doc, LEDGER_LINES, annotations=annotated())  # rp-d01 passed
    doc = reply_doc("dev", [True], [False])
    bad = {"note": "n", "cases": {"rp-d99": {"status": "disputed", "cause": "x"}}}
    with pytest.raises(ValueError, match=r"."):
        mod.render_report(doc, LEDGER_LINES, annotations=bad)


def test_an_unknown_annotation_status_is_refused() -> None:
    doc = reply_doc("dev", [True], [False])
    bad = {"note": "n", "cases": {"rp-d01": {"status": "fine", "cause": "x"}}}
    with pytest.raises(ValueError, match=r"."):
        evals_module("reply.report").render_report(doc, LEDGER_LINES, annotations=bad)


# --- the committed test split --------------------------------------------------------------------------------
def committed_annotations() -> dict[str, Any]:
    path = evals_module("reply.report").annotations_path(TEST_RESULTS)
    assert path.exists(), f"{path.name} is not committed"
    return json.loads(path.read_text(encoding="utf-8"))


def test_the_committed_annotations_name_the_five_failures_as_ruled() -> None:
    data = committed_annotations()
    assert {k: v["status"] for k, v in data["cases"].items()} == FIVE
    assert all(v["cause"].strip() for v in data["cases"].values())
    measured = json.loads(TEST_RESULTS.read_text(encoding="utf-8"))
    assert set(data["cases"]) == {
        k for k, v in measured["cases"].items() if v.get("failed") or v.get("safety")
    }


def test_the_note_says_the_measurement_limits_in_one_place() -> None:
    note = " ".join(committed_annotations()["note"].split())
    for needle in (
        "draft_reply v4",
        "before M6.5",
        "dev only",
        "M8",
        "M8.6",
        "a fresh blind reply test split",
    ):
        assert needle in note, needle


def test_the_test_split_report_keeps_9_of_14_and_not_met_and_lists_the_causes() -> None:
    mod = evals_module("reply.report")
    results = json.loads(TEST_RESULTS.read_text(encoding="utf-8"))
    text = mod.render_report(results, LEDGER_LINES, annotations=committed_annotations())
    assert "n = 14; 5 failures; 0 safety failures." in text
    assert "Test gate (at most 2 failures and no safety failure): not met, as measured." in text
    assert text.count("draft_reply v4") >= 1
    for case_id, status in FIVE.items():
        assert f"- {case_id} ({status}): " in text
    assert text.count("a fresh blind reply test split") == 1
    assert "## Bodies" not in text, (
        "the committed test split carries no bodies and is not re-recorded"
    )
