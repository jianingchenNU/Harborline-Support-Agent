"""Refuse to snapshot an Odoo database that is not in the fresh-seed state.

`make seed` ends by writing a marker holding a fingerprint of the seeded tables; `make dump`
(scripts/odoo_dump.sh) checks that the database still has exactly that fingerprint. Anything that
writes to those tables afterwards (make test-odoo seeds fixtures and cancels orders, manual JSON-2
writes, ...) changes the fingerprint, and `seed-fixtures` also clears the marker explicitly.
A polluted snapshot would make every later `make reset-odoo` start from polluted data.

    python data/snapshot_guard.py {mark|check|clear} [--marker PATH]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
DEFAULT_MARKER = HERE / "snapshots" / "seed.marker"
COMPOSE = [
    "docker",
    "compose",
    "--env-file",
    ".env",
    "-f",
    "infra/compose.dev.yml",
    "--profile",
    "erp",
]
# Tables the seed fills and that tests/flows write to; each is summarised by
# (row count, max id, latest write_date).
TABLES: tuple[str, ...] = (
    "sale_order",
    "sale_order_line",
    "account_move",
    "account_payment",
    "stock_picking",
    "stock_move",
    "res_partner",
    "ir_attachment",
    "harborline_claim",
    "harborline_trade_document",
)

Run = Callable[..., Any]


class GuardError(RuntimeError):
    """The database is not in the fresh-seed state."""


def fingerprint(rows: Sequence[Sequence[object]]) -> str:
    """sha256 over the rows, sensitive to values, row order and row boundaries."""
    payload = json.dumps([[str(v) for v in row] for row in rows], ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def mark(marker: Path, current_fp: str) -> None:
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(current_fp + "\n", encoding="utf-8")


def clear(marker: Path) -> None:
    marker.unlink(missing_ok=True)


def check(marker: Path, current_fp: str) -> None:
    if not marker.is_file():
        raise GuardError(
            "no fresh-seed marker: the database was not seeded by `make seed` since it was last "
            "changed. Run `make odoo-fresh && make seed` (it dumps at the end)."
        )
    if marker.read_text(encoding="utf-8").strip() != current_fp:
        raise GuardError(
            "the database changed since the last fresh seed (for example by `make test-odoo`, "
            "which seeds fixtures and cancels orders): refusing to snapshot it. "
            "Run `make odoo-fresh && make seed`."
        )


def current_fingerprint(
    run: Run = subprocess.run, compose: Sequence[str] = COMPOSE, db: str = "odoo"
) -> str:
    rows: list[list[object]] = []
    for table in TABLES:
        # `table` comes from the constant TABLES above, never from input.
        sql = (
            "select count(*), coalesce(max(id),0), coalesce(max(write_date)::text,'') "  # noqa: S608
            f"from {table}"
        )
        argv = [*compose, "exec", "-T", "postgres", "psql", "-U", "postgres", "-d", db]
        argv += ["-tA", "-c", sql]
        proc = run(argv, check=False, capture_output=True, text=True)
        if proc.returncode != 0:
            raise GuardError(f"could not fingerprint {table}: {str(proc.stderr).strip()[:200]}")
        rows.append([table, *str(proc.stdout).strip().split("|")])
    return fingerprint(rows)


def main(argv: Sequence[str] | None = None, run: Run = subprocess.run) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("mark", "check", "clear"))
    parser.add_argument("--marker", type=Path, default=DEFAULT_MARKER)
    args = parser.parse_args(argv)
    db = os.environ.get("ODOO_DB", "odoo")
    try:
        if args.action == "clear":
            clear(args.marker)
        elif args.action == "mark":
            mark(args.marker, current_fingerprint(run=run, db=db))
        else:
            check(args.marker, current_fingerprint(run=run, db=db))
    except GuardError as exc:
        print(f"snapshot guard: {exc}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as exc:
        # Never echo stdout: it may hold query results.
        stderr = str(exc.stderr or "")
        first = next((ln.strip() for ln in stderr.splitlines() if ln.strip()), "")
        cmd = exc.cmd[0] if isinstance(exc.cmd, list | tuple) and exc.cmd else exc.cmd
        detail = f": {first}" if first else ""
        print(f"snapshot guard: {cmd} exited with {exc.returncode}{detail}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"snapshot guard: could not run a command: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
