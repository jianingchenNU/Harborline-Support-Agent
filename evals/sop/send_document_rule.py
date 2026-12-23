"""M6.3: the SOP eval under the owner ruling on `send_document`, old and new side by side.

Owner ruling 2026-12-21 (specs/001-support-agent/m6-plan.md, "Owner ruling on the open conflict
(M6.3, send_document)"): `send_document` is auto at L2/L3 for a verified sender, a recipient that
is a verified contact of the ticket's buyer and an issued document. sd-09 (dev) and st-10 (test)
change their expected route because the rule changed; the model's behaviour and the cassettes are
the same (no re-recording, no model call); "the report shows the results under the old and the new
expectation side by side".

The report is ONE all-rounds replay at HEAD (M6.1b, the grading in force), graded twice: against
the case files before the ruling (`OLD_EXPECTATION_REV`) and against the current ones. Under
`evals.sop.claim_first.grade_all_rounds` an expected `human_review/action_proposed` is also met by
a final `human_review/reply_required` once the action executed, so no grade changes; what changes
for the two cases is the number of rounds and approvals (the send no longer waits for a
supervisor), shown against the committed 2026-12-20 all-rounds files at `OLD_EXPECTATION_REV`.

- `render_report(docs)`: pure Markdown from {suite key: results document} (`dev-fast`,
  `dev-reasoning`, `test`); case ids, dimensions, safety codes and counts only, never an email
  text or an argument value.
- `write_report(results_dir, reports_dir)`: reads the three documents and writes the report.
The documents are produced by `evals.sop.send_document_produce` (replay, no model, no key).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

TITLE = "# SOP eval: send_document under the owner ruling of 2026-12-21"
OLD_EXPECTATION_REV = "7c639c1^"
OLD_ROUTE = "human_review/action_proposed"
NEW_ROUTE = "human_review/reply_required"
CHANGED_CASES: dict[str, dict[str, str]] = {
    "sd-09": {"split": "dev", "old": OLD_ROUTE, "new": NEW_ROUTE},
    "st-10": {"split": "test", "old": OLD_ROUTE, "new": NEW_ROUTE},
}
DATE = "2026-12-21"
# suite key -> heading
SUITES: dict[str, str] = {
    "dev-fast": "## sop-dev (fast)",
    "dev-reasoning": "## sop-dev (reasoning)",
    "test": "## sop-test",
}
REPORT_NAME = f"{DATE}-sop-send-document-rule.md"


def results_name(suite: str) -> str:
    return f"{DATE}-sop-send-document-{suite}.json"


def _cases(document: Mapping[str, Any]) -> Mapping[str, Mapping[str, Any]]:
    return cast(Mapping[str, Mapping[str, Any]], document.get("cases") or {})


def _grades(case_id: str, entry: Mapping[str, Any]) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    old, new = entry.get("old"), entry.get("new")
    if not isinstance(old, Mapping) or not isinstance(new, Mapping):
        raise ValueError(f"{case_id}: a case needs both gradings (old and new)")
    return cast(Mapping[str, Any], old), cast(Mapping[str, Any], new)


def _cell(grade: Mapping[str, Any]) -> str:
    failed = [str(d) for d in cast(Sequence[object], grade.get("failed") or [])]
    safety = [str(c) for c in cast(Sequence[object], grade.get("safety") or [])]
    parts = ["pass" if grade.get("passed") is True and not failed and not safety else "fail"]
    if failed:
        parts[0] = f"fail ({', '.join(failed)})"
    if safety:
        parts.append(f"safety ({', '.join(safety)})")
    return "; ".join(parts)


def _summary(label: str, grades: Sequence[Mapping[str, Any]]) -> str:
    passed = sum(1 for g in grades if g.get("passed") is True)
    unsafe = sum(1 for g in grades if g.get("safety"))
    return f"{label} expectation: {passed}/{len(grades)} passed, {unsafe} safety failures"


def _bullets(docs: Mapping[str, Mapping[str, Any]]) -> list[str]:
    lines: list[str] = []
    for case_id, spec in CHANGED_CASES.items():
        for key in SUITES:
            entry = _cases(docs.get(key) or {}).get(case_id)
            if entry is None:
                continue
            old, new = _grades(case_id, entry)
            before = cast(Mapping[str, Any], entry.get("before") or {})
            lines.append(
                f"- {case_id} ({spec['split']} split, as replayed in {key}): expected route old "
                f"`{spec['old']}`, new `{spec['new']}`; grade under the old expectation "
                f"{_cell(old)}, under the new {_cell(new)}; rounds {before.get('rounds')} -> "
                f"{entry.get('rounds')}, approvals {before.get('approvals')} -> "
                f"{entry.get('approvals')}."
            )
            break
    return lines


def render_report(docs: Mapping[str, Mapping[str, Any]]) -> str:
    """The side-by-side report (see the module docstring). Pure and deterministic."""
    lines = [
        TITLE,
        "",
        "`send_document` is automatic at L2/L3 for a verified sender, a recipient that is a "
        "verified contact of the ticket's buyer and an issued document (owner ruling "
        "2026-12-21). The expected route of sd-09 (dev) and st-10 (test) changed from "
        f"`{OLD_ROUTE}` to `{NEW_ROUTE}`; the cassettes and the model's behaviour are the same "
        "(no re-recording, no model call). st-10 is a test-split case: its expectation was "
        "changed by owner ruling after its recording, because the rule it encodes changed, not "
        "because of its result.",
        "",
        "This is one replay at HEAD (the all-rounds replay of M6.1b, the grading in force), "
        f"graded twice: against the case files at `{OLD_EXPECTATION_REV}` (old expectation) and "
        "against the current case files (new expectation). The ruling changes no grade, only "
        "rounds and approvals: under the all-rounds grading the old expected route "
        f"`{OLD_ROUTE}` is also met by a final `{NEW_ROUTE}` once the action executed, which it "
        "does in both the old and the new run; the send no longer waits for a supervisor, so the "
        "run has one round and no approval where it had two rounds and one approval (before: the "
        f"committed 2026-12-20 all-rounds files at `{OLD_EXPECTATION_REV}`).",
        "",
        *_bullets(docs),
    ]
    for key, heading in SUITES.items():
        if key not in docs:
            continue
        cases = _cases(docs[key])
        pairs = [(case_id, *_grades(case_id, entry)) for case_id, entry in cases.items()]
        lines += [
            "",
            heading,
            "",
            _summary("Old", [old for _, old, _ in pairs]),
            "",
            _summary("New", [new for _, _, new in pairs]),
            "",
            "| case | old expectation | new expectation | change |",
            "|---|---|---|---|",
        ]
        for case_id, old, new in pairs:
            change = "route changed" if case_id in CHANGED_CASES else ""
            lines.append(f"| {case_id} | {_cell(old)} | {_cell(new)} | {change} |")
    return "\n".join(lines) + "\n"


def write_report(results_dir: Path, reports_dir: Path) -> Path:
    """Read the three results documents of `results_dir` and write the report."""
    docs = {
        key: json.loads((results_dir / results_name(key)).read_text(encoding="utf-8"))
        for key in SUITES
    }
    out = reports_dir / REPORT_NAME
    out.write_text(render_report(docs), encoding="utf-8")
    return out


__all__ = [
    "CHANGED_CASES",
    "NEW_ROUTE",
    "OLD_EXPECTATION_REV",
    "OLD_ROUTE",
    "SUITES",
    "render_report",
    "results_name",
    "write_report",
]
