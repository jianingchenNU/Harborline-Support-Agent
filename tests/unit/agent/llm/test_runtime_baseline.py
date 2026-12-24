"""M5.0b follow-up: the runtime shares the caps with the committed eval ledger (owner ruling A).

Interface assumed: `Ledger(path, prices, *, phase, run_id, caps=None, baseline=())` where
`baseline` is a sequence of read-only ledger files whose lines count toward the PHASE and PROJECT
totals (never the run total) when reserving. A missing baseline file is an error unless it is the
ledger's own path; a corrupt baseline line is an error; a baseline file is never written.
`build_runtime_router` in live mode passes `evals/ledger/ledger.jsonl` as the baseline.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from common.config import Settings
from fakes.llm_api import HAIKU, REPO, llm, messages, write_prices

ledger_mod: Any = llm("ledger")
prices_mod: Any = llm("prices")
router: Any = llm("router")

COMMITTED = REPO / "evals" / "ledger" / "ledger.jsonl"
BIG = 10**12


def table(tmp_path: Path) -> Any:
    return prices_mod.PriceTable.load(write_prices(tmp_path / "prices.yaml"))


def row(kind: str, rid: str, *, phase: str, run_id: str, cost: int) -> dict[str, Any]:
    base: dict[str, Any] = {
        "type": kind,
        "id": rid,
        "run_id": run_id,
        "phase": phase,
        "suite": "s",
        "case_id": "c",
        "model": HAIKU,
        "at": "2026-12-16T12:00:00+00:00",
        "input_tokens": 1,
        "cost_micro_usd": cost,
    }
    if kind == "reservation":
        base["max_output_tokens"] = 1
        base["price"] = {"source_url": "u", "checked": "2026-12-16"}
    else:
        base.update(output_tokens=1, cache_write_tokens=0, cache_read_tokens=0)
    return base


def write_baseline(path: Path, *, phase: str, run_id: str, cost: int) -> Path:
    rows = [
        row("reservation", "b1", phase=phase, run_id=run_id, cost=cost),
        row("usage", "b1", phase=phase, run_id=run_id, cost=cost),
    ]
    path.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows), encoding="utf-8")
    return path


def make(tmp_path: Path, baseline: list[Path], *, caps: Any = None, run_id: str = "rt") -> Any:
    return ledger_mod.Ledger(
        tmp_path / "runtime.jsonl",
        table(tmp_path),
        phase="M5",
        run_id=run_id,
        caps=caps,
        baseline=baseline,
    )


def reserve(ledger: Any) -> str:
    return ledger.reserve(
        model=HAIKU, input_tokens=1000, max_output_tokens=1000, suite="runtime", case_id="c"
    )


def worst(tmp_path: Path) -> int:
    return table(tmp_path).cost_micro_usd(HAIKU, input_tokens=1000, output_tokens=1000)


def caps(*, run: int = BIG, phase: int = BIG, project: int = BIG) -> Any:
    return ledger_mod.Caps(run_micro_usd=run, phase_micro_usd=phase, project_micro_usd=project)


# --- 1. totals with a baseline --------------------------------------------------------------


def test_baseline_phase_spend_counts_toward_the_phase_cap(tmp_path: Path) -> None:
    w = worst(tmp_path)
    base = write_baseline(tmp_path / "base.jsonl", phase="M5", run_id="eval", cost=5000)
    ledger = make(tmp_path, [base], caps=caps(phase=5000 + w - 1))
    with pytest.raises(ledger_mod.BudgetRefused) as e:
        reserve(ledger)
    assert e.value.reason == "phase_cap"
    assert not (tmp_path / "runtime.jsonl").exists()


def test_the_same_reservation_fits_without_the_baseline_spend(tmp_path: Path) -> None:
    w = worst(tmp_path)
    ledger = make(tmp_path, [], caps=caps(phase=5000 + w - 1))
    assert reserve(ledger)


def test_baseline_phase_spend_at_the_exact_cap_is_allowed(tmp_path: Path) -> None:
    w = worst(tmp_path)
    base = write_baseline(tmp_path / "base.jsonl", phase="M5", run_id="eval", cost=5000)
    assert reserve(make(tmp_path, [base], caps=caps(phase=5000 + w)))


def test_baseline_spend_in_other_phases_counts_toward_the_project_cap_only(
    tmp_path: Path,
) -> None:
    w = worst(tmp_path)
    base = write_baseline(tmp_path / "base.jsonl", phase="M3", run_id="eval", cost=5000)
    with pytest.raises(ledger_mod.BudgetRefused) as e:
        reserve(make(tmp_path, [base], caps=caps(project=5000 + w - 1)))
    assert e.value.reason == "project_cap"
    # not counted toward the M5 phase cap
    assert reserve(make(tmp_path, [base], caps=caps(phase=w)))


def test_baseline_totals_are_visible_in_phase_and_project_totals(tmp_path: Path) -> None:
    base = write_baseline(tmp_path / "base.jsonl", phase="M5", run_id="eval", cost=5000)
    ledger = make(tmp_path, [base])
    assert ledger.phase_total() == 5000
    assert ledger.project_total() == 5000
    assert ledger.run_total() == 0


def test_the_run_cap_ignores_the_baseline_even_for_the_same_run_id(tmp_path: Path) -> None:
    w = worst(tmp_path)
    base = write_baseline(tmp_path / "base.jsonl", phase="M5", run_id="rt", cost=5000)
    assert reserve(make(tmp_path, [base], caps=caps(run=w), run_id="rt"))


def test_own_spend_and_baseline_spend_add_up(tmp_path: Path) -> None:
    w = worst(tmp_path)
    base = write_baseline(tmp_path / "base.jsonl", phase="M5", run_id="eval", cost=5000)
    ledger = make(tmp_path, [base], caps=caps(phase=5000 + w + w - 1))
    reserve(ledger)
    with pytest.raises(ledger_mod.BudgetRefused) as e:
        reserve(ledger)
    assert e.value.reason == "phase_cap"


# --- 2. read-only, fail closed --------------------------------------------------------------


def test_a_baseline_file_is_never_written(tmp_path: Path) -> None:
    w = worst(tmp_path)
    base = write_baseline(tmp_path / "base.jsonl", phase="M5", run_id="eval", cost=5000)
    os.utime(base, (1_000_000_000, 1_000_000_000))
    before = (base.read_bytes(), base.stat().st_mtime_ns)
    ledger = make(tmp_path, [base], caps=caps(phase=5000 + 3 * w))
    rid = reserve(ledger)
    ledger.settle(rid, ledger_mod.Usage(input_tokens=10, output_tokens=5))
    reserve(ledger)
    reserve(ledger)
    with pytest.raises(ledger_mod.BudgetRefused):
        reserve(ledger)
    assert (base.read_bytes(), base.stat().st_mtime_ns) == before
    assert len((tmp_path / "runtime.jsonl").read_text().splitlines()) >= 3


def test_a_refusal_leaves_the_baseline_untouched(tmp_path: Path) -> None:
    base = write_baseline(tmp_path / "base.jsonl", phase="M5", run_id="eval", cost=5000)
    os.utime(base, (1_000_000_000, 1_000_000_000))
    before = (base.read_bytes(), base.stat().st_mtime_ns)
    with pytest.raises(ledger_mod.BudgetRefused):
        reserve(make(tmp_path, [base], caps=caps(phase=1)))
    assert (base.read_bytes(), base.stat().st_mtime_ns) == before


def test_a_missing_baseline_is_an_error(tmp_path: Path) -> None:
    with pytest.raises((FileNotFoundError, ValueError)):
        reserve(make(tmp_path, [tmp_path / "nope.jsonl"]))
    assert not (tmp_path / "nope.jsonl").exists()
    assert not (tmp_path / "runtime.jsonl").exists()


def test_the_ledgers_own_path_may_be_a_missing_baseline(tmp_path: Path) -> None:
    own = tmp_path / "runtime.jsonl"
    assert reserve(make(tmp_path, [own]))
    # counted once, not twice
    assert make(tmp_path, [own]).phase_total() == worst(tmp_path)


@pytest.mark.parametrize("bad", ["not json\n", "[]\n", '{"type": "mystery"}\n'])
def test_a_corrupt_baseline_is_an_error(tmp_path: Path, bad: str) -> None:
    base = tmp_path / "base.jsonl"
    base.write_text(bad, encoding="utf-8")
    with pytest.raises(ValueError, match="corrupt"):
        reserve(make(tmp_path, [base]))
    assert base.read_text(encoding="utf-8") == bad
    assert not (tmp_path / "runtime.jsonl").exists()


def test_a_baseline_line_in_an_unknown_phase_is_an_error(tmp_path: Path) -> None:
    base = write_baseline(tmp_path / "base.jsonl", phase="M9", run_id="eval", cost=1)
    with pytest.raises(ValueError, match="corrupt"):
        reserve(make(tmp_path, [base]))


# --- 3. the runtime router uses the committed eval ledger as its baseline -------------------


def committed_project_total() -> int:
    costs: dict[str, int] = {}
    for line in COMMITTED.read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        if r["type"] == "override":  # a logged re-recording has no cost
            continue
        costs[r["id"]] = r["cost_micro_usd"]  # usage line overrides the reservation
    return sum(costs.values())


def live_settings(tmp_path: Path) -> Settings:
    return Settings(  # pyright: ignore[reportCallIssue]
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url="postgresql+asyncpg://u:p@localhost/db",  # pyright: ignore[reportArgumentType]
        valkey_url="redis://localhost:6379/1",  # pyright: ignore[reportArgumentType]
        model_mode="live",
        runtime_live_models=True,
        runtime_ledger_path=tmp_path / "runtime-ledger.jsonl",
    )


def counting_factory() -> Any:
    from langchain_core.language_models import BaseChatModel
    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from pydantic import Field

    class Counting(BaseChatModel):
        calls: list[int] = Field(default_factory=list)

        @property
        def _llm_type(self) -> str:
            return "counting"

        def _generate(self, messages: Any, stop: Any = None, run_manager: Any = None, **kw: Any):
            self.calls.append(1)
            msg = AIMessage(
                content="ok",
                usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
            )
            return ChatResult(generations=[ChatGeneration(message=msg)])

    models = {"fast": Counting(), "reasoning": Counting()}
    return models, lambda role: models[role]


def test_runtime_router_counts_the_committed_ledger_toward_the_project_cap(
    tmp_path: Path,
) -> None:
    models, factory = counting_factory()
    prices = prices_mod.PriceTable.load(router.PRICES_PATH)
    r = router.build_runtime_router(
        live_settings(tmp_path),
        cassette_root=tmp_path,
        inner_factory=factory,
        prices=prices,
        caps=ledger_mod.Caps(project_micro_usd=committed_project_total() + 1),
    )
    with pytest.raises(ledger_mod.BudgetRefused) as e:
        r.get("fast").invoke(messages())
    assert e.value.reason == "project_cap"
    assert models["fast"].calls == []
    assert not (tmp_path / "runtime-ledger.jsonl").exists()


def test_runtime_router_with_default_caps_succeeds_and_never_writes_the_committed_ledger(
    tmp_path: Path,
) -> None:
    before = (COMMITTED.read_bytes(), COMMITTED.stat().st_mtime_ns)
    models, factory = counting_factory()
    r = router.build_runtime_router(
        live_settings(tmp_path),
        cassette_root=tmp_path,
        inner_factory=factory,
        prices=prices_mod.PriceTable.load(router.PRICES_PATH),
    )
    assert r.get("fast").invoke(messages()).content == "ok"
    assert len(models["fast"].calls) == 1
    assert (COMMITTED.read_bytes(), COMMITTED.stat().st_mtime_ns) == before
    rows = (tmp_path / "runtime-ledger.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(rows) == 2
