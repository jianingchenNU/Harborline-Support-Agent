"""M10.2: port codes become names, the other codes of our enums are findings."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any, get_args

import pytest

from erp_gateway.status import OrderStatus
from guards.system_codes import PORT_NAMES, SYSTEM_CODES, system_code_findings, with_port_names

TRANSFORM = Path(__file__).parents[3] / "data/transform_online_retail.py"


def test_the_lists_hold_every_order_status_and_every_port_of_our_data() -> None:
    assert set(get_args(OrderStatus)) <= set(SYSTEM_CODES)
    spec = importlib.util.spec_from_file_location("m10_transform", TRANSFORM)
    assert spec is not None
    assert spec.loader is not None
    data: Any = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = data  # its dataclasses look their module up
    spec.loader.exec_module(data)
    assert {data.POL, "NLRTM", *data.POD_BY_COUNTRY.values()} <= set(PORT_NAMES)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("It sails from CNNGB to GBFXT.", "It sails from Ningbo to Felixstowe."),
        ("Ningbo (CNNGB) - DKAAR (Aarhus)", "Ningbo - Aarhus"),
        ("Route CNNGB/DEHAM", "Route Ningbo/Hamburg"),
        ("from (Ningbo, CNNGB) by sea", "from (Ningbo) by sea"),
        ("Shanghai CNSHA-17", "Shanghai CNSHA-17"),
        ("PO-CNNGB-17 and cnngb", "PO-CNNGB-17 and cnngb"),
    ],
)
def test_a_port_code_becomes_the_name(text: str, expected: str) -> None:
    assert with_port_names(text) == expected


def test_only_a_code_written_as_a_code_is_found() -> None:
    (one, two) = system_code_findings("Status: IN_PRODUCTION. It is not SHIPPED, not SHIPPED.")
    assert one.detail.startswith("IN_PRODUCTION ")
    assert two.detail.startswith("SHIPPED ")
    clean = "Order SO-2026-01842 (PO SHIPPED-12) has shipped FOB in USD; the PI is attached."
    assert system_code_findings(clean) == []
