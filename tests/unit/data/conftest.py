"""Fixtures for the M1.2 transform tests. `transform_online_retail` is imported lazily so a
missing module only fails the transform tests, not the rest of this directory."""

from __future__ import annotations

import csv
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

SAMPLE_CSV = Path(__file__).resolve().parents[2] / "fixtures" / "online_retail" / "sample.csv"

HS_MAP: dict[str, str] = {
    "mug": "6912",
    "candle": "3406",
    "cushion": "9404",
    "bag": "4202",
    "sign": "8310",
    "party": "4823",
}


def load_rows(path: Path = SAMPLE_CSV) -> list[Any]:
    from transform_online_retail import RawRow

    out: list[Any] = []
    with path.open(newline="", encoding="utf-8") as fh:
        for rec in csv.DictReader(fh):
            out.append(
                RawRow(
                    invoice=rec["Invoice"],
                    stock_code=rec["StockCode"],
                    description=rec["Description"],
                    quantity=int(rec["Quantity"]),
                    invoice_date=datetime.strptime(rec["InvoiceDate"], "%Y-%m-%d %H:%M:%S"),  # noqa: DTZ007
                    price=Decimal(rec["Price"]),
                    customer_id=rec["Customer ID"] or None,
                    country=rec["Country"],
                )
            )
    return out


@pytest.fixture(scope="session")
def hs_map() -> dict[str, str]:
    return dict(HS_MAP)


@pytest.fixture(scope="session")
def raw_rows() -> list[Any]:
    return load_rows()


@pytest.fixture(scope="session")
def cfg() -> Any:
    from transform_online_retail import TransformConfig

    # small caps; high flag/delay rates so the tiny fixture exercises those branches
    return TransformConfig(
        n_products=30,
        n_buyers=10,
        max_orders=60,
        flag_rate=0.5,
        delay_rate=0.5,
        # low thresholds so the sample's order values (~$65-$2,400) hit every shipment mode
        sea_fcl_min_usd_minor=100_000,
        sea_lcl_min_usd_minor=40_000,
        air_min_usd_minor=15_000,
    )


@pytest.fixture(scope="session")
def built(raw_rows: list[Any], cfg: Any, hs_map: dict[str, str]) -> dict[str, list[Any]]:
    from transform_online_retail import transform

    return transform(raw_rows, cfg, hs_map)
