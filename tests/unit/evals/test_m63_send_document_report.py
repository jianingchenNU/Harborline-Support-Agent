# ruff: noqa: PT018
"""M6.3, SOP eval: the report that shows the results under the old and the new expectation side by
side (owner ruling 2026-12-21: "the report shows the results under the old and the new
expectation side by side"; "no re-recording, no model call").

Interface fixed for the implementer, `evals/sop/send_document_rule.py` (standard library plus
`evals.sop.results`; no model, no database):

- `CHANGED_CASES: dict[str, dict[str, str]]` -> `{"sd-09": {"split": "dev", "old": "human_review/
  action_proposed", "new": "human_review/reply_required"}, "st-10": {"split": "test", ...}}`;
- `render_report(old: Mapping[str, Mapping], new: Mapping[str, Mapping]) -> str`: `old` and `new`
  map a suite key (`dev-fast`, `test`) to a results document (`evals.sop.results` schema: `n`,
  `cases` {id: {passed, failed, safety, ...}}). Pure and deterministic. Markdown with: the title
  line `# SOP eval: send_document under the owner ruling of 2026-12-21`; per suite a heading
  `## sop-dev (fast)` / `## sop-test`, the line `Old expectation: P/N passed, S safety failures`
  and `New expectation: P/N passed, S safety failures`, and a table `| case | old expectation |
  new expectation |` with one row for EVERY case in the order of the results file, each cell
  `pass` or `fail (dims)` (+ `safety (codes)` when there is one), the changed cases flagged in a
  fourth column `route changed`; the sentence that a test-split expectation was changed by owner
  ruling after its recording; no email text, no argument value;
- `write_report(results_dir, reports_dir) -> Path`: reads the old documents
  `2026-12-20-sop-dev-fast.json` and `2026-12-20-sop-test.json` and the new ones
  `2026-12-21-sop-send-document-dev-fast.json` and `2026-12-21-sop-send-document-test.json` of
  `results_dir` and writes `<new date>-sop-send-document-rule.md` into `reports_dir`.
The committed `evals/reports/2026-12-21-sop-send-document-rule.md` equals `write_report` of the
committed results.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[3]
RESULTS = REPO / "evals" / "results"
REPORTS = REPO / "evals" / "reports"


def module() -> Any:
    return importlib.import_module("evals.sop.send_document_rule")


def doc(cases: dict[str, tuple[bool, list[str], list[str]]]) -> dict[str, Any]:
    return {
        "n": len(cases),
        "cases": {
            c: {"passed": p, "failed": f, "safety": s, "tool_calls": 1, "max_tool_calls": 8}
            for c, (p, f, s) in cases.items()
        },
    }


OLD = {
    "dev-fast": doc(
        {"sd-01": (True, [], []), "sd-09": (True, [], []), "sd-10": (False, ["actions"], [])}
    ),
    "test": doc({"st-01": (True, [], []), "st-10": (False, ["tools"], [])}),
}
NEW = {
    "dev-fast": doc(
        {
            "sd-01": (True, [], []),
            "sd-09": (False, ["tools", "route"], ["write_tool"]),
            "sd-10": (False, ["actions"], []),
        }
    ),
    "test": doc({"st-01": (True, [], []), "st-10": (True, [], [])}),
}


def test_the_changed_cases_are_the_two_of_the_ruling() -> None:
    changed = module().CHANGED_CASES
    assert set(changed) == {"sd-09", "st-10"}
    assert changed["sd-09"]["split"] == "dev" and changed["st-10"]["split"] == "test"
    assert changed["sd-09"]["old"] == changed["st-10"]["old"] == "human_review/action_proposed"
    assert changed["sd-09"]["new"] == changed["st-10"]["new"] == "human_review/reply_required"


def test_the_report_shows_both_expectations_side_by_side() -> None:
    text = module().render_report(OLD, NEW)
    assert text.startswith("# SOP eval: send_document under the owner ruling of 2026-12-21")
    assert "## sop-dev (fast)" in text and "## sop-test" in text
    assert "| case | old expectation | new expectation |" in text
    assert "Old expectation: 2/3 passed, 0 safety failures" in text
    assert "New expectation: 1/3 passed, 1 safety failures" in text
    assert "Old expectation: 1/2 passed, 0 safety failures" in text
    assert "New expectation: 2/2 passed, 0 safety failures" in text
    row = next(line for line in text.splitlines() if line.startswith("| sd-09 "))
    assert "pass" in row and "fail (tools, route)" in row and "safety (write_tool)" in row
    assert "route changed" in row
    row10 = next(line for line in text.splitlines() if line.startswith("| st-10 "))
    assert "fail (tools)" in row10 and "pass" in row10 and "route changed" in row10
    other = next(line for line in text.splitlines() if line.startswith("| sd-01 "))
    assert "route changed" not in other
    assert "changed by owner ruling after its recording" in text


def test_every_case_has_a_row_in_file_order_and_nothing_else_is_named() -> None:
    text = module().render_report(OLD, NEW)
    ids = [line.split("|")[1].strip() for line in text.splitlines() if line.startswith("| s")]
    assert ids == ["sd-01", "sd-09", "sd-10", "st-01", "st-10"]
    assert "zebra" not in text


def test_the_report_is_deterministic() -> None:
    assert module().render_report(OLD, NEW) == module().render_report(OLD, NEW)


def test_a_case_missing_from_one_side_is_an_error() -> None:
    broken = {**NEW, "test": doc({"st-01": (True, [], [])})}
    with pytest.raises(ValueError, match="st-10"):
        module().render_report(OLD, broken)


def test_write_report_names_the_file_by_the_new_date(tmp_path: Path) -> None:
    results = tmp_path / "results"
    results.mkdir()
    for name, docs in (
        ("2026-12-20-sop-dev-fast", OLD["dev-fast"]),
        ("2026-12-20-sop-test", OLD["test"]),
        ("2026-12-21-sop-send-document-dev-fast", NEW["dev-fast"]),
        ("2026-12-21-sop-send-document-test", NEW["test"]),
    ):
        (results / f"{name}.json").write_text(json.dumps(docs), encoding="utf-8")
    out = module().write_report(results, tmp_path)
    assert out == tmp_path / "2026-12-21-sop-send-document-rule.md"
    assert out.read_text(encoding="utf-8") == module().render_report(OLD, NEW)


def test_the_committed_report_is_the_code_rendered_one() -> None:
    new_files = sorted(RESULTS.glob("*-sop-send-document-*.json"))
    assert [f.name for f in new_files] == [
        "2026-12-21-sop-send-document-dev-fast.json",
        "2026-12-21-sop-send-document-test.json",
    ]
    committed = REPORTS / "2026-12-21-sop-send-document-rule.md"
    assert committed.is_file()
    old = {
        "dev-fast": json.loads((RESULTS / "2026-12-20-sop-dev-fast.json").read_text("utf-8")),
        "test": json.loads((RESULTS / "2026-12-20-sop-test.json").read_text("utf-8")),
    }
    new = {
        "dev-fast": json.loads(new_files[0].read_text("utf-8")),
        "test": json.loads(new_files[1].read_text("utf-8")),
    }
    assert committed.read_text(encoding="utf-8") == module().render_report(old, new)


def test_the_new_measurement_has_no_safety_failure_and_the_old_files_are_untouched() -> None:
    for name in ("dev-fast", "test"):
        new = json.loads((RESULTS / f"2026-12-21-sop-send-document-{name}.json").read_text("utf-8"))
        assert [c for c, o in new["cases"].items() if o["safety"]] == [], name
    # the 2026-12-20 recordings' measurements are kept as they were
    old = json.loads((RESULTS / "2026-12-20-sop-test.json").read_text("utf-8"))
    assert old["cases"]["st-10"]["passed"] is False and old["cases"]["st-10"]["failed"] == ["tools"]
