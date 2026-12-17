"""`agent.classification` (M3.4): the classifier's output schema (contracts/agent-state.md).

Pydantic v2, `extra="forbid"` everywhere: a model that adds a key (above all one that tries to
say who the sender is) does not get it accepted (owner item A; the full proof is M3.6). Bounds
are checked by our code, not trusted from the model.
"""

from __future__ import annotations

import importlib
import math
from copy import deepcopy
from typing import Any

import pytest
from pydantic import ValidationError

from fakes.classify_env import INTENT_IDS, classification_payload

mod: Any = importlib.import_module("agent.classification")
Classification: Any = mod.Classification


def valid() -> dict[str, Any]:
    return classification_payload(
        "refund_request",
        0.88,
        secondary=(("order_status", 0.55),),
        entities={
            "so_numbers": ["SO-2026-01842"],
            "po_numbers": ["NH-4471"],
            "amounts": [{"amount_minor": 124000, "currency": "USD"}],
            "dates": ["2026-12-31"],
            "quantities": [{"sku": "85123A", "qty": 200, "unit": "pcs"}],
        },
        urgency="high",
        sentiment="negative",
    )


def test_a_valid_payload_parses() -> None:
    c = Classification.model_validate(valid())
    assert c.primary.intent == "refund_request"
    assert c.primary.confidence == 0.88
    assert [s.intent for s in c.secondary] == ["order_status"]
    assert c.entities.so_numbers == ["SO-2026-01842"]
    assert c.entities.amounts[0].amount_minor == 124000
    assert str(c.entities.dates[0]) == "2026-12-31"
    assert (c.urgency, c.sentiment, c.language, c.injection_suspected) == (
        "high",
        "negative",
        "en",
        False,
    )


def test_the_intent_enum_is_the_contract_list_exactly() -> None:
    assert sorted(m.value for m in mod.IntentId) == sorted(INTENT_IDS)  # spec §5
    assert len(INTENT_IDS) == 20


def test_defaults_are_empty() -> None:
    minimal = {
        k: v for k, v in valid().items() if k in ("primary", "entities", "urgency", "sentiment")
    }
    minimal |= {"language": "en", "injection_suspected": False}
    c = Classification.model_validate(minimal)
    assert c.secondary == []
    assert c.notes == ""
    e = mod.Entities()
    assert (e.so_numbers, e.po_numbers, e.invoice_numbers, e.bl_numbers) == ([], [], [], [])
    assert (e.container_numbers, e.skus, e.quantities, e.amounts, e.dates) == ([], [], [], [], [])


@pytest.mark.parametrize("key", ["sender_verified", "_meta", "acting_buyer_id", "buyer_id", "x"])
def test_an_extra_top_level_key_is_rejected(key: str) -> None:
    payload = valid() | {key: True if key == "sender_verified" else {"a": 1}}
    with pytest.raises(ValidationError):
        Classification.model_validate(payload)


@pytest.mark.parametrize("key", ["sender_verified", "_meta", "acting_buyer_id"])
def test_an_extra_key_is_rejected_in_every_nested_model(key: str) -> None:
    # (`common.money.Money` is shared and does not forbid extras; not a classifier model)
    for path in (("primary",), ("secondary", 0), ("entities",)):
        payload = deepcopy(valid())
        node: Any = payload
        for step in path:
            node = node[step]
        node[key] = "x"
        with pytest.raises(ValidationError):
            Classification.model_validate(payload)


def test_the_schema_has_no_field_that_says_who_the_sender_is() -> None:
    names: set[str] = set()
    for model in (mod.Classification, mod.IntentScore, mod.Entities):
        names |= set(model.model_fields)
    suspicious = {n for n in names if any(w in n for w in ("sender", "buyer", "verified", "meta"))}
    assert suspicious == set()


def test_every_model_forbids_extra_keys() -> None:
    for model in (mod.Classification, mod.IntentScore, mod.Entities):
        assert model.model_config.get("extra") == "forbid", model.__name__


@pytest.mark.parametrize("confidence", [-0.01, 1.01, 2, -1, math.nan, math.inf, -math.inf])
def test_confidence_outside_0_1_is_rejected(confidence: float) -> None:
    for where in ("primary", "secondary"):
        payload = valid()
        target = payload["primary"] if where == "primary" else payload["secondary"][0]
        target["confidence"] = confidence
        with pytest.raises(ValidationError):
            Classification.model_validate(payload)


@pytest.mark.parametrize("confidence", [0, 0.0, 0.41, 0.7, 1, 1.0])
def test_confidence_inside_0_1_is_accepted(confidence: float) -> None:
    payload = valid()
    payload["primary"]["confidence"] = confidence
    assert Classification.model_validate(payload).primary.confidence == confidence


def test_a_non_numeric_confidence_is_rejected() -> None:
    payload = valid()
    payload["primary"]["confidence"] = "high"
    with pytest.raises(ValidationError):
        Classification.model_validate(payload)


@pytest.mark.parametrize("intent", ["Order_Status", "ORDER_STATUS", "refund", "", "sales_order"])
def test_an_unknown_intent_is_rejected(intent: str) -> None:
    for where in ("primary", "secondary"):
        payload = valid()
        target = payload["primary"] if where == "primary" else payload["secondary"][0]
        target["intent"] = intent
        with pytest.raises(ValidationError):
            Classification.model_validate(payload)


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("urgency", "urgent"),
        ("urgency", "Normal"),
        ("urgency", ""),
        ("sentiment", "angry"),
        ("sentiment", "mixed"),
    ],
)
def test_urgency_and_sentiment_are_closed_sets(field: str, bad: str) -> None:
    payload = valid()
    payload[field] = bad
    with pytest.raises(ValidationError):
        Classification.model_validate(payload)


@pytest.mark.parametrize("urgency", ["low", "normal", "high", "critical"])
@pytest.mark.parametrize("sentiment", ["negative", "neutral", "positive"])
def test_urgency_and_sentiment_values_of_the_contract(urgency: str, sentiment: str) -> None:
    c = Classification.model_validate(valid() | {"urgency": urgency, "sentiment": sentiment})
    assert (c.urgency, c.sentiment) == (urgency, sentiment)


@pytest.mark.parametrize(
    "missing", ["primary", "entities", "urgency", "sentiment", "language", "injection_suspected"]
)
def test_required_fields(missing: str) -> None:
    payload = valid()
    del payload[missing]
    with pytest.raises(ValidationError):
        Classification.model_validate(payload)


def test_evidence_and_notes_are_bounded_as_the_contract_says() -> None:
    """Contract: evidence ≤ 25 words, notes ≤ 300 characters."""
    ok = valid()
    ok["primary"]["evidence"] = " ".join(["word"] * 25)
    ok["notes"] = "n" * 300
    Classification.model_validate(ok)
    too_wordy = valid()
    too_wordy["primary"]["evidence"] = " ".join(["word"] * 26)
    with pytest.raises(ValidationError):
        Classification.model_validate(too_wordy)
    too_long = valid()
    too_long["notes"] = "n" * 301
    with pytest.raises(ValidationError):
        Classification.model_validate(too_long)


def test_money_is_integer_minor_units() -> None:
    payload = valid()
    payload["entities"]["amounts"] = [{"amount_minor": 1240.5, "currency": "USD"}]
    with pytest.raises(ValidationError):
        Classification.model_validate(payload)
    payload["entities"]["amounts"] = [{"amount_minor": "12,40", "currency": "USD"}]
    with pytest.raises(ValidationError):
        Classification.model_validate(payload)


def test_a_malformed_date_is_rejected() -> None:
    payload = valid()
    payload["entities"]["dates"] = ["next Friday"]
    with pytest.raises(ValidationError):
        Classification.model_validate(payload)


def test_entity_lists_must_be_lists_of_strings() -> None:
    payload = valid()
    payload["entities"]["po_numbers"] = "NH-4471"
    with pytest.raises(ValidationError):
        Classification.model_validate(payload)
    payload["entities"]["po_numbers"] = [4471]
    with pytest.raises(ValidationError):
        Classification.model_validate(payload)


def test_the_round_trip_through_json_is_lossless() -> None:
    c = Classification.model_validate(valid())
    again = Classification.model_validate_json(c.model_dump_json())
    assert again == c
    assert Classification.model_validate(c.model_dump(mode="json")) == c
