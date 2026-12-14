"""M1.2: neutral seed record models (erp_gateway.seed): strict, frozen, UTC-only."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from pydantic import ValidationError

from erp_gateway.seed import SEED_FILES, Buyer, CreditNote, Invoice, Product

NOW = datetime(2026, 12, 9, tzinfo=UTC)


def _invoice(**over: Any) -> Invoice:
    base: dict[str, Any] = {
        "ref": "INV-1",
        "order_ref": "SO-2026-00001",
        "kind": "deposit",
        "date": NOW,
        "currency": "USD",
        "amount_minor": 1000,
    }
    return Invoice(**{**base, **over})


def _product(**over: Any) -> Product:
    base: dict[str, Any] = {
        "ref": "P-1",
        "sku": "1",
        "name": "Mug",
        "list_price_usd_minor": 250,
        "moq": 12,
        "carton_qty": 12,
        "hs_code": None,
        "certifications": [],
        "category": "kitchen",
    }
    return Product(**{**base, **over})


def test_thirteen_files() -> None:
    assert len(SEED_FILES) == 13
    assert {"fx_rates", "events", "credit_notes", "documents"} <= set(SEED_FILES)


def test_extra_fields_forbidden() -> None:
    with pytest.raises(ValidationError):
        _invoice(surprise=1)
    with pytest.raises(ValidationError):
        _product(surprise=1)


@pytest.mark.parametrize("bad", [10.5, 10.0, "100", True])
def test_money_must_be_strict_int(bad: Any) -> None:
    with pytest.raises(ValidationError):
        _invoice(amount_minor=bad)
    with pytest.raises(ValidationError):
        _product(list_price_usd_minor=bad)


def test_credit_note_money_strict_int() -> None:
    kwargs: dict[str, Any] = {
        "ref": "CN-1",
        "order_ref": "SO-2026-00001",
        "date": NOW,
        "currency": "GBP",
        "reason": "cancelled",
        "source_invoice": "C540000",
    }
    assert CreditNote(**kwargs, amount_minor=500).amount_minor == 500
    with pytest.raises(ValidationError):
        CreditNote(**kwargs, amount_minor=5.0)  # pyright: ignore[reportArgumentType]


def test_unknown_currency_rejected() -> None:
    with pytest.raises(ValidationError):
        _invoice(currency="XXX")
    with pytest.raises(ValidationError):
        _invoice(currency="usd")


def test_naive_datetime_rejected() -> None:
    with pytest.raises(ValidationError):
        _invoice(date=datetime(2026, 1, 1))  # noqa: DTZ001


def test_non_utc_offset_rejected() -> None:
    with pytest.raises(ValidationError):
        _invoice(date=datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=2))))


def test_utc_accepted() -> None:
    assert _invoice(date=datetime(2026, 1, 1, tzinfo=UTC)).date.utcoffset() == timedelta(0)


def test_records_are_frozen() -> None:
    inv = _invoice()
    with pytest.raises(ValidationError):
        inv.amount_minor = 5  # type: ignore[misc]


def _buyer(**over: Any) -> Buyer:
    base: dict[str, Any] = {
        "ref": "B-1",
        "name": "Acme GmbH",
        "country": "DE",
        "currency": "EUR",
        "payment_terms": "30/70 T/T",
        "incoterm": "FOB",
        "flags": [],
    }
    return Buyer(**{**base, **over})


def test_buyer_lc_capable_defaults_to_false() -> None:
    assert _buyer().lc_capable is False
    assert Buyer.model_fields["lc_capable"].default is False


def test_buyer_lc_capable_roundtrips_through_json() -> None:
    b = _buyer(lc_capable=True)
    assert b.lc_capable is True
    assert Buyer.model_validate_json(b.model_dump_json()).lc_capable is True
    assert '"lc_capable":true' in b.model_dump_json()


def test_buyer_lc_capable_is_strict_bool() -> None:
    with pytest.raises(ValidationError):
        _buyer(lc_capable="maybe")
