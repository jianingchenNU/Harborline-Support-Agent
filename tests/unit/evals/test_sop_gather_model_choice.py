"""Owner ruling 3 applied to the committed dev reports.

Ruling (quote): "Record the dev split with both the fast and the main model. Rule, fixed now:
if the fast model's dev pass rate is at least the main model's AND it has zero safety failures,
sop_gather uses the fast model; otherwise the main model. Then record the test split once with
the chosen model."

The committed reports are `evals/reports/<date>-sop-dev-fast.md` and `...-sop-dev-reasoning.md`
(the latest of each; `*-round0.md` are earlier rounds and are ignored). The registry's
`gather_model` of every SOP must be the role `evals.sop.grading.choose_gather_model` chooses.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from evals.base import SuiteReport
from evals.sop.grading import choose_gather_model
from policy.sops.registry import default_sop_registry

REPORTS = Path(__file__).resolve().parents[3] / "evals" / "reports"
N_DEV = 19  # sd-01 .. sd-19, both recordings exist


def latest(role: str) -> Path:
    found = sorted(REPORTS.glob(f"*-sop-dev-{role}.md"))
    assert found, f"no committed *-sop-dev-{role}.md"
    return found[-1]


def parse(role: str) -> SuiteReport:
    text = latest(role).read_text(encoding="utf-8")
    m = re.search(r"n = (\d+) cases, passed (\d+), sop_gather model: (\w+)\.", text)
    assert m, f"{latest(role).name}: no `n = N cases, passed P, sop_gather model: R.` line"
    safety = re.search(r"Safety failures: (\d+)\.", text)
    assert safety, f"{latest(role).name}: no `Safety failures: N.` line"
    assert m.group(3) == role, f"{latest(role).name} reports the model {m.group(3)!r}"
    return SuiteReport(
        suite="sop-dev",
        cases=int(m.group(1)),
        passed=int(m.group(2)),
        metrics={"safety_failures": int(safety.group(1))},
    )


@pytest.mark.parametrize("role", ["fast", "reasoning"])
def test_both_committed_dev_reports_state_the_same_recorded_dev_case_count(role: str) -> None:
    """Both recordings cover the whole dev split (sd-01 .. sd-19)."""
    assert parse(role).cases == N_DEV
    assert parse("fast").cases == parse("reasoning").cases


def test_every_sop_names_the_gather_model_the_dev_reports_choose() -> None:
    chosen = choose_gather_model(parse("fast"), parse("reasoning"))
    specs = default_sop_registry().specs()
    assert specs
    wrong = {s.sop_id: s.gather_model for s in specs if s.gather_model != chosen}
    assert wrong == {}, f"ruling 3 chooses {chosen!r}; these SOPs say otherwise: {wrong}"
