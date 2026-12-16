"""`erp_gateway.idempotency.payload_hash`: the canonical hash that decides whether a repeated
idempotency key is a retry (same hash) or a reuse (different hash). Pure logic."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from common.money import Money
from erp_gateway.idempotency import payload_hash
from erp_gateway.models import ClaimLineInput, LineChange

B = "B-10421"
SO = "SO-2026-01842"


def eur(minor: int) -> Money:
    return Money(amount_minor=minor, currency="EUR")


ARGS: dict[str, Any] = {"so_no": SO, "amount": eur(1000), "reason": "short shipment"}


def test_hash_is_a_sha256_hex_digest() -> None:
    assert re.fullmatch(r"[0-9a-f]{64}", payload_hash("create_credit_note", B, ARGS))


def test_hash_is_deterministic() -> None:
    assert payload_hash("create_credit_note", B, ARGS) == payload_hash(
        "create_credit_note", B, dict(ARGS)
    )


def test_dict_key_order_is_irrelevant() -> None:
    reordered = dict(reversed(list(ARGS.items())))
    assert list(reordered) != list(ARGS)
    assert payload_hash("create_credit_note", B, ARGS) == payload_hash(
        "create_credit_note", B, reordered
    )


def test_hash_differs_by_operation() -> None:
    assert payload_hash("create_credit_note", B, ARGS) != payload_hash("create_refund", B, ARGS)


def test_hash_differs_by_buyer() -> None:
    assert payload_hash("create_credit_note", B, ARGS) != payload_hash(
        "create_credit_note", "B-20001", ARGS
    )


def test_hash_differs_by_any_argument() -> None:
    base = payload_hash("create_credit_note", B, ARGS)
    for change in (
        {"so_no": "SO-2026-02001"},
        {"amount": eur(1001)},
        {"amount": Money(amount_minor=1000, currency="USD")},
        {"reason": "other"},
    ):
        assert payload_hash("create_credit_note", B, {**ARGS, **change}) != base, change
    assert payload_hash("create_credit_note", B, {**ARGS, "extra": 1}) != base
    assert (
        payload_hash("create_credit_note", B, {k: v for k, v in ARGS.items() if k != "reason"})
        != base
    )


def test_expected_version_and_idempotency_key_are_not_part_of_the_hash() -> None:
    base = payload_hash("create_credit_note", B, ARGS)
    assert payload_hash("create_credit_note", B, {**ARGS, "expected_version": "7"}) == base
    assert payload_hash("create_credit_note", B, {**ARGS, "expected_version": "9"}) == base
    assert payload_hash("create_credit_note", B, {**ARGS, "idempotency_key": "k-1"}) == base
    both = {**ARGS, "expected_version": "3", "idempotency_key": "k-2"}
    assert payload_hash("create_credit_note", B, both) == base


def test_money_is_canonicalised_as_amount_minor_and_currency() -> None:
    as_dict = {"amount": {"amount_minor": 1000, "currency": "EUR"}}
    assert payload_hash("create_refund", B, {"amount": eur(1000)}) == payload_hash(
        "create_refund", B, as_dict
    )


def test_pydantic_models_are_hashed_through_model_dump_json() -> None:
    line = LineChange(sku="P-100", new_qty=5)
    as_dict = {"changes": [line.model_dump(mode="json")]}
    assert payload_hash("change_order_lines", B, {"changes": [line]}) == payload_hash(
        "change_order_lines", B, as_dict
    )
    other = {"changes": [LineChange(sku="P-100", new_qty=6)]}
    assert payload_hash("change_order_lines", B, {"changes": [line]}) != payload_hash(
        "change_order_lines", B, other
    )
    claim = ClaimLineInput(sku="P-100", qty_affected=2, amount=eur(500))
    nested = {"lines": [claim.model_dump(mode="json")]}
    assert payload_hash("create_claim", B, {"lines": [claim]}) == payload_hash(
        "create_claim", B, nested
    )


def test_datetimes_are_utc_iso_8601() -> None:
    utc = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)
    plus_two = datetime(2026, 12, 1, 11, 30, tzinfo=timezone(timedelta(hours=2)))
    assert utc == plus_two
    assert payload_hash("register_document_sent", B, {"sent_at": utc}) == payload_hash(
        "register_document_sent", B, {"sent_at": plus_two}
    )
    assert payload_hash("register_document_sent", B, {"sent_at": utc}) == payload_hash(
        "register_document_sent", B, {"sent_at": utc.isoformat()}
    )
    later = utc + timedelta(minutes=1)
    assert payload_hash("register_document_sent", B, {"sent_at": utc}) != payload_hash(
        "register_document_sent", B, {"sent_at": later}
    )


def test_hash_is_sha256_of_the_canonical_json_with_sorted_keys_and_compact_separators() -> None:
    """The canonical form is part of the contract: commerce-mcp and the addon ledger compare
    these hashes across processes. The envelope is {operation, buyer_id, args}."""
    got = payload_hash("update_contact", B, {"contact_id": "C-1", "phone": "+45 1"})
    candidates = []
    args = {"contact_id": "C-1", "phone": "+45 1"}
    for envelope in (
        {"operation": "update_contact", "buyer_id": B, "args": args},
        {"operation": "update_contact", "buyer_id": B, **args},
    ):
        text = json.dumps(envelope, sort_keys=True, separators=(",", ":"))
        candidates.append(hashlib.sha256(text.encode()).hexdigest())
    assert got in candidates


_scalars = st.one_of(st.integers(), st.text(max_size=8), st.booleans(), st.none())
_args = st.dictionaries(
    st.text(min_size=1, max_size=6).filter(
        lambda k: k not in {"expected_version", "idempotency_key"}
    ),
    st.one_of(_scalars, st.lists(_scalars, max_size=3)),
    max_size=6,
)


@given(args=_args, seed=st.randoms(use_true_random=False))
def test_property_hash_is_stable_under_dict_reordering(args: dict[str, Any], seed: Any) -> None:
    items = list(args.items())
    seed.shuffle(items)
    assert payload_hash("update_contact", B, args) == payload_hash("update_contact", B, dict(items))


@given(args=_args, version=st.text(max_size=8), key=st.text(max_size=8))
def test_property_version_and_key_never_change_the_hash(
    args: dict[str, Any], version: str, key: str
) -> None:
    noisy = {**args, "expected_version": version, "idempotency_key": key}
    assert payload_hash("cancel_order", B, args) == payload_hash("cancel_order", B, noisy)
