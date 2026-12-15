"""Credit invariant in the transform output: per order, credit notes <= amount paid.

Credit notes used to be capped per note at the order total only, so an order cancelled twice
(or cancelled while only partly paid) was over-credited. `_credit_notes` now caps each note at
(paid - already credited on that order) and drops notes with no capacity left.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from test_wholesale_calibration import HS, synthetic_rows
from transform_online_retail import RawRow, TransformConfig, write_build
from transform_online_retail import transform as _transform


def transform(rows: list[RawRow], cfg: TransformConfig) -> dict[str, list[Any]]:
    return _transform(rows, cfg, HS)  # pyright: ignore[reportReturnType]


def check_build(build: Path) -> list[str]:
    from sanity import check_build as check

    return check(build)


def _paid(out: dict[str, list[Any]]) -> dict[str, int]:
    invoice_order = {i.ref: i.order_ref for i in out["invoices"]}
    paid: dict[str, int] = defaultdict(int)
    for p in out["payments"]:
        paid[invoice_order[p.invoice_ref]] += p.amount_minor
    return dict(paid)


def _credited(out: dict[str, list[Any]]) -> dict[str, int]:
    credited: dict[str, int] = defaultdict(int)
    for c in out["credit_notes"]:
        credited[c.order_ref] += c.amount_minor
    return dict(credited)


def _row(invoice: str, code: str, qty: int, day: datetime, customer: str) -> RawRow:
    return RawRow(invoice, code, f"{code} MUG", qty, day, Decimal("1.25"), customer, "Germany")


def _scenario(*cancel_qtys: int) -> dict[str, list[Any]]:
    """One buyer: a fully paid wholesale order (qty 24 -> 288 units), then cancellations of
    `cancel_qtys` (x12 each) on later days. A second buyer buys last so the first order is old."""
    rows = [
        _row("500001", "A1001", 24, datetime(2011, 1, 10, 10), "17001"),  # noqa: DTZ001
        _row("500002", "A1002", 24, datetime(2011, 4, 20, 10), "17002"),  # noqa: DTZ001
    ]
    for n, qty in enumerate(cancel_qtys):
        rows.append(
            _row(f"C50010{n}", "A1001", -qty, datetime(2011, 1, 15 + n, 10), "17001")  # noqa: DTZ001
        )
    return transform(rows, TransformConfig())


def test_two_cancellations_of_the_whole_order_credit_it_once() -> None:
    out = _scenario(24, 24)
    order = next(o for o in out["orders"] if o.buyer_ref == "B-17001")
    assert _paid(out)[order.ref] == order.amount_total_minor  # arranged: fully paid
    assert [c.amount_minor for c in out["credit_notes"]] == [order.amount_total_minor]
    assert [c.ref for c in out["credit_notes"]] == ["CN-C500100"]  # the first note survives


def test_second_note_is_capped_at_the_remaining_paid_amount() -> None:
    out = _scenario(12, 24)  # half the order, then a whole order's worth
    order = next(o for o in out["orders"] if o.buyer_ref == "B-17001")
    first, second = out["credit_notes"]
    assert (first.ref, second.ref) == ("CN-C500100", "CN-C500101")
    assert 0 < first.amount_minor < order.amount_total_minor
    assert second.amount_minor == order.amount_total_minor - first.amount_minor


def test_notes_within_capacity_are_kept_untouched() -> None:
    out = _scenario(6, 6)
    assert len(out["credit_notes"]) == 2
    assert len({c.amount_minor for c in out["credit_notes"]}) == 1  # same qty, same amount


def test_credit_is_limited_by_paid_not_by_order_total() -> None:
    """A note against an order with nothing paid yet has no capacity and is dropped."""
    rows = [
        _row("500001", "A1001", 24, datetime(2011, 1, 10, 10), "17001"),  # noqa: DTZ001
        _row("C500100", "A1001", -24, datetime(2011, 1, 12, 10), "17001"),  # noqa: DTZ001
    ]
    out = transform(rows, TransformConfig())  # the only order is the newest: no deposit paid yet
    assert _paid(out) == {}
    assert out["credit_notes"] == []


def test_scenario_is_deterministic() -> None:
    a, b = _scenario(12, 24), _scenario(12, 24)
    assert [c.model_dump() for c in a["credit_notes"]] == [
        c.model_dump() for c in b["credit_notes"]
    ]


def test_invariant_on_the_fixture_sample(built: dict[str, list[Any]]) -> None:
    paid, credited = _paid(built), _credited(built)
    assert built["credit_notes"]
    for ref, amount in credited.items():
        assert amount <= paid.get(ref, 0), ref


def test_invariant_on_the_synthetic_300_orders() -> None:
    out = transform(synthetic_rows(), TransformConfig())
    paid, credited = _paid(out), _credited(out)
    for ref, amount in credited.items():
        assert amount <= paid.get(ref, 0), ref


def test_sanity_check_is_clean_on_the_synthetic_300_orders(tmp_path: Path) -> None:
    out = transform(synthetic_rows(), TransformConfig())
    write_build(out, tmp_path, TransformConfig())
    assert check_build(tmp_path) == []


def test_sanity_check_is_clean_on_the_fixture_sample(
    tmp_path: Path, built: dict[str, list[Any]], cfg: Any
) -> None:
    write_build(built, tmp_path, cfg)
    assert check_build(tmp_path) == []


def test_sanity_check_is_clean_on_the_cancellation_scenario(tmp_path: Path) -> None:
    out = _scenario(24, 24, 12)
    write_build(out, tmp_path, TransformConfig())
    assert check_build(tmp_path) == []
