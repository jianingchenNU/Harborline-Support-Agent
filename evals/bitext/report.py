"""The combined Bitext report (M3.9, owner ruling 2026-12-17): dev sample under classify
prompt 2 (frozen in `dev_v2_result.json`), dev sample and test sample under the current prompt.

Pure rendering: no model, no cassette, no file but the frozen result. Ids and labels only,
never utterance text. Written by `python -m evals.run --split-report PATH` (replay only).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from evals.base import SuiteReport
from evals.grading import bitext_accuracy

DEV_V2_RESULT_PATH = Path(__file__).resolve().parent / "dev_v2_result.json"
PROMPT = "classify"


def load_dev_v2(path: Path = DEV_V2_RESULT_PATH) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def _major(version: str) -> str:
    """`3 (2026-12-17, ...)` -> `3`."""
    match = re.match(r"\s*(\d+)", version)
    return match.group(1) if match else version.strip()


def _misclassified(title: str, wrong: list[dict[str, str]]) -> list[str]:
    lines = ["", f"## {title}: misclassified ({len(wrong)})", ""]
    if not wrong:
        return [*lines, "None."]
    lines += ["| Id | Expected | Got |", "|---|---|---|"]
    lines += [f"| `{w['id']}` | {w['expected']} | {w['got']} |" for w in wrong]
    return lines


def render_split_report(
    v2: dict[str, Any],
    dev: SuiteReport,
    test: SuiteReport,
    *,
    dev_rows: list[dict[str, Any]],
    model_id: str,
    date: str,
) -> str:
    """Markdown with the columns `dev v2 | dev v<n> | test v<n>`, overall and per expected
    intent. The v2 column is recomputed from the frozen predictions against `dev_rows`."""
    predictions: dict[str, str] = v2["predictions"]
    pairs = [(str(r["expected"]), predictions[str(r["id"])]) for r in dev_rows]
    v2_accuracy, v2_per_intent = bitext_accuracy(pairs)
    v2_correct = sum(1 for want, got in pairs if want == got)
    v2_wrong = [
        {"id": str(r["id"]), "expected": want, "got": got}
        for r, (want, got) in zip(dev_rows, pairs, strict=True)
        if want != got
    ]
    version = dev.prompt_versions.get(PROMPT, "?")
    n = _major(version)
    threshold: float = test.metrics["threshold"]
    test_accuracy: float = test.metrics["accuracy"]
    verdict = "reached" if test_accuracy >= threshold else "NOT reached"
    dev_pi: dict[str, float] = dev.metrics["per_intent"]
    test_pi: dict[str, float] = test.metrics["per_intent"]
    intents = sorted({*v2_per_intent, *dev_pi, *test_pi})

    def cell(values: dict[str, float], intent: str) -> str:
        return f"{values[intent]:.2f}" if intent in values else "—"

    lines = [
        f"# Bitext robustness, dev/test split: eval report {date}",
        "",
        f"Mode: replay, model: `{model_id}`",
        "",
        f"Prompt versions: dev v2 = `{PROMPT}` {v2['prompt_version']} (frozen result "
        f"`evals/bitext/dev_v2_result.json`, model `{v2['model']}`); dev v{n} and test v{n} = "
        f"`{PROMPT}` {version}",
        "",
        f"The {threshold:.2f} threshold applies to the test sample only "
        f"(suite `{test.suite}`, `evals/bitext/test.jsonl`): {test_accuracy:.3f}, {verdict}. "
        f"The dev sample (suite `{dev.suite}`, `evals/bitext/dev.jsonl`) is the sample the "
        "prompt was revised against; it is reported without a threshold.",
        "",
        f"| | dev v2 | dev v{n} | test v{n} |",
        "|---|---|---|---|",
        f"| Overall | {v2_accuracy:.3f} | {dev.metrics['accuracy']:.3f} | {test_accuracy:.3f} |",
        f"| Correct of {len(dev_rows)} / {dev.cases} / {test.cases} "
        f"| {v2_correct} | {dev.passed} | {test.passed} |",
    ]
    lines += [
        f"| {intent} | {cell(v2_per_intent, intent)} | {cell(dev_pi, intent)} "
        f"| {cell(test_pi, intent)} |"
        for intent in intents
    ]
    lines += _misclassified("dev v2", v2_wrong)
    lines += _misclassified(f"dev v{n}", dev.metrics.get("misclassified") or [])
    lines += _misclassified(f"test v{n}", test.metrics.get("misclassified") or [])
    return "\n".join(lines) + "\n"


__all__ = ["DEV_V2_RESULT_PATH", "load_dev_v2", "render_split_report"]
