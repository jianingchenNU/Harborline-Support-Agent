"""Pre-seed sanity check of a build dir (`data/build/*.jsonl`).

Violations are returned as human-readable strings; `make seed` refuses to seed a build with any.

- credit invariant: per order, the sum of credit notes <= amount paid (sum of the payments of
  the order's invoices). The build has no refunds file; cash refunds only exist at runtime and
  are capped by the gateway.
- every order's total equals the sum of its lines;
- every credit note references an existing order and uses that order's currency.

    python data/sanity.py [build_dir]
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent


def _rows(build_dir: Path, stem: str) -> Iterator[dict[str, Any]]:
    path = build_dir / f"{stem}.jsonl"
    if not path.is_file():
        return
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def check_build(build_dir: Path) -> list[str]:
    violations: list[str] = []
    orders = {o["ref"]: o for o in _rows(build_dir, "orders")}
    line_total: dict[str, int] = defaultdict(int)
    for line in _rows(build_dir, "order_lines"):
        line_total[line["order_ref"]] += int(line["subtotal_minor"])
    invoice_order = {i["ref"]: i["order_ref"] for i in _rows(build_dir, "invoices")}
    paid: dict[str, int] = defaultdict(int)
    for payment in _rows(build_dir, "payments"):
        order_ref = invoice_order.get(payment["invoice_ref"])
        if order_ref is not None:
            paid[order_ref] += int(payment["amount_minor"])
    credited: dict[str, int] = defaultdict(int)
    for note in _rows(build_dir, "credit_notes"):
        order = orders.get(note["order_ref"])
        if order is None:
            violations.append(f"{note['ref']}: order {note['order_ref']} does not exist")
            continue
        if note["currency"] != order["currency"]:
            violations.append(
                f"{note['ref']}: currency {note['currency']} differs from order "
                f"{order['ref']} currency {order['currency']}"
            )
        credited[order["ref"]] += int(note["amount_minor"])

    for ref, order in orders.items():
        total = int(order["amount_total_minor"])
        if total != line_total.get(ref, 0):
            violations.append(
                f"{ref}: order total {total} != sum of lines {line_total.get(ref, 0)}"
            )
    for ref in sorted(credited):
        if credited[ref] > paid.get(ref, 0):
            violations.append(f"{ref} credited {credited[ref]} > paid {paid.get(ref, 0)}")
    return violations


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    build_dir = Path(args[0]) if args else HERE / "build"
    violations = check_build(build_dir)
    for violation in violations:
        print(violation, file=sys.stderr)
    if violations:
        print(f"sanity: {len(violations)} violation(s) in {build_dir}", file=sys.stderr)
        return 1
    print(f"sanity: {build_dir} ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
