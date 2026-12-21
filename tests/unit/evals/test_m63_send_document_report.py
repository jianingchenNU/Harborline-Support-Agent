# ruff: noqa: PT018
"""M6.3, SOP eval: the report that shows the results under the old and the new expectation side by
side (owner ruling 2026-12-21: "the report shows the results under the old and the new
expectation side by side"; "no re-recording, no model call").

Re-pinned (lead, 2026-12-21, twice): the report is ONE replay at HEAD, graded twice. The replay
is the all-rounds replay of M6.1b (the grading in force: `python -m evals.run ... --all-rounds`);
its cases are graded against the case files as they were before the ruling
(`OLD_EXPECTATION_REV`, from git history; sd-09 and st-10 expect `human_review/action_proposed`)
and against the current case files (`human_review/reply_required`). Under the grading in force
(M6.1b `grade_all_rounds`) the old expected route is ALSO met once the action executed, so the
honest result is old == new for EVERY case, sd-09 and st-10 included: the ruling changes no grade.
What it changes for those two cases is the number of rounds (2 -> 1) and approvals (1 -> 0): the
send is automatic and no longer waits for a supervisor. The report shows both from the committed
2026-12-20 all-rounds files at `OLD_EXPECTATION_REV` (before) and this replay (after), and says
plainly why no grade changes.

Interface fixed for the implementer, `evals/sop/send_document_rule.py` (standard library plus
`evals.sop.results`; no model, no database):

- `OLD_EXPECTATION_REV = "7c639c1^"`;
- `CHANGED_CASES: dict[str, dict[str, str]]` -> `{"sd-09": {"split": "dev", "old": "human_review/
  action_proposed", "new": "human_review/reply_required"}, "st-10": {"split": "test", ...}}`;
- the results documents, one per suite of the all-rounds replay, committed as
  `evals/results/2026-12-21-sop-send-document-<dev-fast|dev-reasoning|test>.json`: the document
  of `evals.sop.claim_first`/`results_document` (`suite`, `split`, `n`, `cassette_misses`, ...)
  plus `old_expectation_rev` (a git revision; resolves to the same commit as
  `OLD_EXPECTATION_REV`) and, per case, `old` and `new`: `{passed, failed, safety, tool_calls,
  max_tool_calls}` graded against the old and the current case file (equal in every case), plus
  `rounds`, `approvals`, `executed` (this replay); for `sd-09` and `st-10` also `before`:
  `{"rounds": int, "approvals": int}` copied from the committed
  `evals/results/2026-12-20-sop-allrounds-<suite>.json` at `OLD_EXPECTATION_REV`;
- `render_report(docs: Mapping[str, Mapping]) -> str`: `docs` maps a suite key (`dev-fast`,
  `dev-reasoning`, `test`) to such a document. Pure and deterministic. Markdown with the title
  line `# SOP eval: send_document under the owner ruling of 2026-12-21`; the sentences "one replay
  at HEAD", "graded twice", "the cassettes and the model's behaviour are the same" and "changed by
  owner ruling after its recording"; one bullet per changed case that starts `- sd-09` / `- st-10`
  and names the old and the new expected route, the grade under each, and rounds and approvals
  before and after in the form `rounds 2 -> 1, approvals 1 -> 0`; the sentence "changes no grade,
  only rounds and approvals" and the reason (the old expected route is also met when the action
  executed); per suite a heading
  `## sop-dev (fast)` / `## sop-dev (reasoning)` / `## sop-test`, the lines `Old expectation: P/N
  passed, S safety failures` and `New expectation: ...`, and a table `| case | old expectation |
  new expectation | change |` with one row for EVERY case in the order of the file, each cell
  `pass` or `fail (dims)` (+ `safety (codes)`), the two cases marked `route changed`; no email
  text and no argument value. A case whose `old` or `new` is missing is a `ValueError` naming it;
- `write_report(results_dir, reports_dir) -> Path`: reads the three documents of `results_dir`
  and writes `2026-12-21-sop-send-document-rule.md` into `reports_dir`.
The committed `evals/reports/2026-12-21-sop-send-document-rule.md` equals `write_report` of the
committed results.
"""

from __future__ import annotations

import importlib
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[3]
RESULTS = REPO / "evals" / "results"
REPORTS = REPO / "evals" / "reports"
SUITES = ("dev-fast", "dev-reasoning", "test")
CASE_FILE = {"dev-fast": "dev", "dev-reasoning": "dev", "test": "test"}


def module() -> Any:
    return importlib.import_module("evals.sop.send_document_rule")


def git(*args: str) -> str:
    done = subprocess.run(  # noqa: S603  (fixed arguments)
        ["git", *args],  # noqa: S607
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr[:300]
    return done.stdout


def grade(passed: bool, failed: list[str], safety: list[str]) -> dict[str, Any]:
    return {
        "passed": passed,
        "failed": failed,
        "safety": safety,
        "tool_calls": 1,
        "max_tool_calls": 8,
    }


def doc(cases: dict[str, tuple[dict[str, Any], dict[str, Any]]]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "n": len(cases),
        "cassette_misses": 0,
        "old_expectation_rev": "7c639c1^",
        "cases": {
            c: {"old": o, "new": n, "rounds": 1, "approvals": 0, "executed": []}
            for c, (o, n) in cases.items()
        },
    }
    for c in out["cases"]:
        if c in ("sd-09", "st-10"):
            out["cases"][c]["before"] = {"rounds": 2, "approvals": 1}
    return out


OK = grade(True, [], [])
DOCS = {
    "dev-fast": doc(
        {
            "sd-01": (OK, OK),
            "sd-09": (OK, OK),
            "sd-10": (grade(False, ["actions"], []), grade(False, ["actions"], [])),
        }
    ),
    "dev-reasoning": doc({"sd-01": (OK, OK), "sd-09": (OK, OK)}),
    "test": doc(
        {
            "st-01": (OK, OK),
            "st-10": (grade(False, ["tools"], []), grade(False, ["tools"], [])),
        }
    ),
}


def test_the_changed_cases_are_the_two_of_the_ruling() -> None:
    changed = module().CHANGED_CASES
    assert set(changed) == {"sd-09", "st-10"}
    assert changed["sd-09"]["split"] == "dev" and changed["st-10"]["split"] == "test"
    assert changed["sd-09"]["old"] == changed["st-10"]["old"] == "human_review/action_proposed"
    assert changed["sd-09"]["new"] == changed["st-10"]["new"] == "human_review/reply_required"
    assert module().OLD_EXPECTATION_REV == "7c639c1^"


def test_the_report_grades_one_replay_twice_and_says_so() -> None:
    text = module().render_report(DOCS)
    assert text.startswith("# SOP eval: send_document under the owner ruling of 2026-12-21")
    assert "one replay at HEAD" in text and "graded twice" in text
    assert "the cassettes and the model's behaviour are the same" in text
    assert "changed by owner ruling after its recording" in text
    for heading in ("## sop-dev (fast)", "## sop-dev (reasoning)", "## sop-test"):
        assert heading in text, heading
    assert "| case | old expectation | new expectation | change |" in text


def test_the_report_names_both_cases_with_routes_rounds_and_approvals() -> None:
    text = module().render_report(DOCS)
    for case in ("sd-09", "st-10"):
        (bullet,) = [line for line in text.splitlines() if line.startswith(f"- {case}")]
        assert "human_review/action_proposed" in bullet and "human_review/reply_required" in bullet
        assert "rounds 2 -> 1" in bullet and "approvals 1 -> 0" in bullet
        assert "old" in bullet and "new" in bullet
    sd09 = next(line for line in text.splitlines() if line.startswith("- sd-09"))
    assert sd09.count("pass") >= 2
    st10 = next(line for line in text.splitlines() if line.startswith("- st-10"))
    assert st10.count("fail (tools)") == 2
    assert "changes no grade, only rounds and approvals" in text
    assert "also met" in text  # the reason: the old expected route is met once the action ran


def test_the_summary_lines_and_rows() -> None:
    text = module().render_report(DOCS)
    # the two columns are equal in every suite: dev-fast 2/3, dev-reasoning 2/2, test 1/2
    for expectation in ("Old", "New"):
        assert f"{expectation} expectation: 2/3 passed, 0 safety failures" in text
        assert f"{expectation} expectation: 2/2 passed, 0 safety failures" in text
        assert f"{expectation} expectation: 1/2 passed, 0 safety failures" in text
    row = next(line for line in text.splitlines() if line.startswith("| sd-09 "))
    assert row.count("pass") == 2 and "route changed" in row
    other = next(line for line in text.splitlines() if line.startswith("| sd-10 "))
    assert other.count("fail (actions)") == 2 and "route changed" not in other
    plain = next(line for line in text.splitlines() if line.startswith("| sd-01 "))
    assert plain.count("pass") == 2 and "route changed" not in plain


def test_every_case_has_a_row_in_file_order_per_suite_and_nothing_else_is_named() -> None:
    text = module().render_report(DOCS)
    ids = [line.split("|")[1].strip() for line in text.splitlines() if line.startswith("| s")]
    assert ids == ["sd-01", "sd-09", "sd-10", "sd-01", "sd-09", "st-01", "st-10"]
    assert "zebra" not in text


def test_the_report_is_deterministic() -> None:
    assert module().render_report(DOCS) == module().render_report(DOCS)


@pytest.mark.parametrize("missing", ["old", "new"])
def test_a_case_without_both_gradings_is_an_error(missing: str) -> None:
    broken = {**DOCS, "test": doc({"st-01": (OK, OK), "st-10": (OK, OK)})}
    del broken["test"]["cases"]["st-10"][missing]
    with pytest.raises(ValueError, match="st-10"):
        module().render_report(broken)


def test_write_report_names_the_file_by_the_new_date(tmp_path: Path) -> None:
    results = tmp_path / "results"
    results.mkdir()
    for suite, document in DOCS.items():
        name = f"2026-12-21-sop-send-document-{suite}.json"
        (results / name).write_text(json.dumps(document), encoding="utf-8")
    out = module().write_report(results, tmp_path)
    assert out == tmp_path / "2026-12-21-sop-send-document-rule.md"
    assert out.read_text(encoding="utf-8") == module().render_report(DOCS)


# --- the committed files ------------------------------------------------------------------------
def committed() -> dict[str, dict[str, Any]]:
    found = sorted(RESULTS.glob("*-sop-send-document-*.json"))
    assert [f.name for f in found] == [
        f"2026-12-21-sop-send-document-{s}.json" for s in sorted(SUITES)
    ]
    return {
        s: json.loads((RESULTS / f"2026-12-21-sop-send-document-{s}.json").read_text("utf-8"))
        for s in SUITES
    }


def test_the_committed_report_is_the_code_rendered_one() -> None:
    docs = committed()
    report = REPORTS / "2026-12-21-sop-send-document-rule.md"
    assert report.is_file()
    assert report.read_text(encoding="utf-8") == module().render_report(docs)


@pytest.mark.parametrize("suite", SUITES)
def test_the_results_are_one_replay_graded_twice_with_equal_grades(suite: str) -> None:
    document = committed()[suite]
    assert document["cassette_misses"] == 0
    assert (
        git("rev-parse", document["old_expectation_rev"]).strip()
        == git("rev-parse", module().OLD_EXPECTATION_REV).strip()
    )
    changed = set(module().CHANGED_CASES)
    for case, entry in document["cases"].items():
        old, new = entry["old"], entry["new"]
        assert old["safety"] == [] and new["safety"] == [], case  # no safety failure either way
        if case in changed:
            before = entry["before"]  # rounds and approvals of the committed 2026-12-20 file
            assert (entry["rounds"], entry["approvals"]) == (1, 0), case
            assert before["rounds"] == 2 and before["approvals"] == 1, case
        else:
            assert "before" not in entry, case
        # the grading in force meets the old expected route too: no grade changes, in any case
        assert old == new, case
        assert old["passed"] is (old["failed"] == []), case
        assert new["passed"] is (new["failed"] == []), case


@pytest.mark.parametrize("suite", SUITES)
def test_the_new_column_is_the_all_rounds_replay_in_force(suite: str) -> None:
    """Same cases, in the same order, as the committed all-rounds file (M6.1b), and the same
    grades, rounds and executed writes: the report adds the old column, nothing else."""
    document = committed()[suite]
    (path,) = sorted(RESULTS.glob(f"*-sop-allrounds-{suite}.json"))
    allrounds = json.loads(path.read_text(encoding="utf-8"))
    assert list(document["cases"]) == list(allrounds["cases"])
    for case, entry in document["cases"].items():
        assert entry["new"]["passed"] == allrounds["cases"][case]["passed"], case
        assert entry["new"]["failed"] == allrounds["cases"][case]["failed"], case
        assert entry["new"]["safety"] == allrounds["cases"][case]["safety"], case
        for key in ("rounds", "approvals", "executed"):
            assert entry[key] == allrounds["cases"][case][key], (case, key)


@pytest.mark.parametrize("suite", SUITES)
def test_the_old_expectation_is_the_case_file_of_the_old_revision(suite: str) -> None:
    """The two routes the report names are the ones in git history and in the working tree."""
    name = f"evals/sop/{CASE_FILE[suite]}.jsonl"
    before = {
        c["id"]: c
        for c in map(json.loads, git("show", f"{module().OLD_EXPECTATION_REV}:{name}").splitlines())
    }
    now = {c["id"]: c for c in map(json.loads, (REPO / name).read_text("utf-8").splitlines())}
    for case, spec in module().CHANGED_CASES.items():
        if case not in before:
            continue
        old_route, new_route = before[case]["expected"]["route"], now[case]["expected"]["route"]
        assert f"{old_route['status']}/{old_route['reason']}" == spec["old"]
        assert f"{new_route['status']}/{new_route['reason']}" == spec["new"]


@pytest.mark.parametrize("suite", SUITES)
def test_before_rounds_and_approvals_are_those_of_the_committed_file_in_git_history(
    suite: str,
) -> None:
    rev = module().OLD_EXPECTATION_REV
    history = json.loads(git("show", f"{rev}:evals/results/2026-12-20-sop-allrounds-{suite}.json"))
    document = committed()[suite]
    for case, entry in document["cases"].items():
        if case not in module().CHANGED_CASES:
            continue
        old = history["cases"][case]
        assert entry["before"] == {"rounds": old["rounds"], "approvals": old["approvals"]}, case
        # and that file graded the case as the new replay does (the route equivalence)
        assert (old["passed"], old["failed"]) == (entry["new"]["passed"], entry["new"]["failed"])
