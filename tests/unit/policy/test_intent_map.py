"""Static intent -> SOP map kept as data (M3.4; FR-SOP-01 "each intent maps to exactly one SOP id").

`policy.sops.intent_map.load_intent_map()` reads `intent_map.yaml`. The expected table is
transcribed from spec §5 (SOP id and "Max risk" tier). M5.2 later checks that every mapped SOP
id exists in the SOP registry; here only the map itself is pinned.
"""

from __future__ import annotations

import dataclasses
import importlib
from pathlib import Path
from typing import Any

import pytest

from fakes.classify_env import INTENT_IDS

mod: Any = importlib.import_module("policy.sops.intent_map")

# spec §5: intent -> (SOP id, max risk tier as an int: R0..R4)
SPEC_TABLE: dict[str, tuple[str, int]] = {
    "order_status": ("SOP-ORD-01", 0),
    "shipping_docs_request": ("SOP-DOC-01", 1),
    "invoice_payment_inquiry": ("SOP-PAY-01", 0),
    "payment_details_change": ("SOP-SEC-01", 4),
    "order_modification": ("SOP-ORD-02", 2),
    "order_cancellation": ("SOP-ORD-03", 2),
    "delivery_delay_complaint": ("SOP-ORD-04", 1),
    "damage_claim": ("SOP-CLM-01", 3),
    "shortage_wrong_item": ("SOP-CLM-02", 3),
    "quality_complaint": ("SOP-CLM-03", 3),
    "refund_request": ("SOP-REF-01", 3),
    "return_request": ("SOP-REF-02", 2),
    "customs_duties_inquiry": ("SOP-KB-01", 0),
    "product_info": ("SOP-KB-02", 0),
    "sample_request": ("SOP-SAL-01", 1),
    "quote_request": ("SOP-SAL-02", 0),  # "R0 (handoff)"
    "contact_update": ("SOP-ACC-01", 2),
    "legal_or_chargeback": ("SOP-ESC-01", 4),
    "auto_reply_or_noise": ("SOP-NOI-01", 0),
    "other": ("SOP-GEN-01", 0),
}


def test_the_transcribed_table_covers_the_taxonomy() -> None:
    assert set(SPEC_TABLE) == set(INTENT_IDS)


def test_the_data_file_exists_next_to_the_loader() -> None:
    assert (Path(mod.__file__).parent / "intent_map.yaml").is_file()


def test_the_map_covers_every_intent_exactly() -> None:
    loaded = mod.load_intent_map()
    assert set(loaded) == set(INTENT_IDS)  # no missing intent, no unknown key
    assert len(loaded) == 20


def test_sop_ids_and_risk_tiers_equal_the_spec_table() -> None:
    loaded = mod.load_intent_map()
    got = {k: (v.sop_id, v.risk_tier) for k, v in loaded.items()}
    assert got == SPEC_TABLE


def test_keys_are_plain_intent_values_and_tiers_are_ints() -> None:
    for key, route in mod.load_intent_map().items():
        assert type(key) is str
        assert type(route.sop_id) is str
        assert type(route.risk_tier) is int
        assert 0 <= route.risk_tier <= 4


def test_every_intent_has_exactly_one_sop_and_sop_ids_are_distinct() -> None:
    sops = [r.sop_id for r in mod.load_intent_map().values()]
    assert len(sops) == len(set(sops)) == 20


def test_a_route_has_exactly_the_two_documented_fields() -> None:
    route_cls = mod.IntentRoute
    fields = set(getattr(route_cls, "model_fields", None) or {})
    if not fields:
        fields = {f.name for f in dataclasses.fields(route_cls)}
    assert fields == {"sop_id", "risk_tier"}


def test_the_loader_is_stable_between_calls() -> None:
    assert mod.load_intent_map() == mod.load_intent_map()


@pytest.mark.parametrize("intent", ["payment_details_change", "legal_or_chargeback"])
def test_never_auto_intents_are_tier_r4(intent: str) -> None:
    assert mod.load_intent_map()[intent].risk_tier == 4
