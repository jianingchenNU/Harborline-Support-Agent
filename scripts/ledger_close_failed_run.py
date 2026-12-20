"""Close the open reservations of one failed recording run with ledger `failure` lines.

One-off (SOP dev tuning 2, 2026-12-20). Why: the recorder had no failure path when the sonnet
gather run `20261220T064941Z-037614` happened. Every request of that run raised
`AnthropicInvalidRequestError` after its reservation, so its 13 reservations were left without
a closing line. Since then the recorder closes such a reservation itself (`Ledger.fail`); this
script does the same, after the fact, for a run that predates it.

    uv run python scripts/ledger_close_failed_run.py RUN_ID ERROR_TYPE [--ledger PATH]

It appends through the `Ledger` API only (the same lock, strict parser and line format as the
recorder; no existing line is changed). It touches only the run's OPEN reservations: one that
already has a usage or failure line is never touched, and a run with no open reservation is
refused (exit 1), so running it twice changes nothing. Each failure line keeps the reserved
worst case as its cost (counted as spent). Afterwards it prints the run's total and exits 1
when it is over the run cap.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from agent.llm.ledger import Caps, Ledger
from agent.llm.prices import PriceTable

REPO = Path(__file__).resolve().parents[1]
LEDGER_PATH = REPO / "evals" / "ledger" / "ledger.jsonl"
PRICES_PATH = REPO / "evals" / "ledger" / "prices.yaml"


def _run_phase(path: Path, run_id: str) -> str | None:
    """The phase of the run's reservations (one phase per run), None when it has none."""
    phases = {
        row["phase"]
        for row in (json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x)
        if row.get("type") == "reservation" and row.get("run_id") == run_id
    }
    if len(phases) > 1:
        raise ValueError(f"run {run_id} has reservations in several phases: {sorted(phases)}")
    return phases.pop() if phases else None


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ledger_close_failed_run", allow_abbrev=False)
    parser.add_argument("run_id")
    parser.add_argument("error_type", help="the exception type name (never a message)")
    parser.add_argument("--ledger", type=Path, default=LEDGER_PATH)
    args = parser.parse_args(argv)
    run_id: str = args.run_id
    error_type: str = args.error_type
    path: Path = args.ledger

    phase = _run_phase(path, run_id)
    if phase is None:
        print(f"run {run_id} has no reservation in {path}", file=sys.stderr)
        return 1
    ledger = Ledger(path, PriceTable.load(PRICES_PATH), phase=phase, run_id=run_id)
    open_ids = ledger.open_reservations(run_id)
    if not open_ids:
        print(f"run {run_id} has no open reservation: nothing to close", file=sys.stderr)
        return 1
    closed = sum(ledger.fail(rid, error_type) for rid in open_ids)
    total = ledger.run_total()
    cap = Caps().run_micro_usd
    print(
        f"closed {len(open_ids)} reservations of run {run_id} ({closed} micro-USD); "
        f"run total {total} micro-USD, run cap {cap}"
    )
    return 0 if total <= cap else 1


if __name__ == "__main__":
    raise SystemExit(main())
