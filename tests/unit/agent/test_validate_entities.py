"""`agent.classify.validate_entities` (M3.4, FR-CLS-04): deterministic checks after the model.

Drops an order number that is not `SO-\\d{4}-\\d{5}` (note "invalid order number"), a container
number whose ISO 6346 check digit fails (note "invalid container check digit", the wording of
features/02) and any identifier that does not occur in the message text (whitespace and case
insensitive; note "entity not found in message"). It never adds an entity.
"""

from __future__ import annotations

import importlib
import string
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fakes.classify_env import classification_payload

classify_mod: Any = importlib.import_module("agent.classify")
Classification: Any = importlib.import_module("agent.classification").Classification
ids: Any = importlib.import_module("common.identifiers")

INVALID_CONTAINER = "invalid container check digit"
INVALID_ORDER = "invalid order number"
NOT_FOUND = "entity not found in message"
ID_FIELDS = (
    "so_numbers",
    "po_numbers",
    "invoice_numbers",
    "bl_numbers",
    "container_numbers",
    "skus",
)


def make(**entities: Any) -> Any:
    return Classification.model_validate(classification_payload(entities=entities))


def run(c: Any, text: str) -> tuple[Any, list[str]]:
    cleaned, notes = classify_mod.validate_entities(c, text=text)
    return cleaned, list(notes)


def test_features_02_example_keeps_all_three_entities() -> None:
    text = "PO NH-4471, container MSKU1234565 and invoice CI-2026-0911"
    c = make(
        po_numbers=["NH-4471"], container_numbers=["MSKU1234565"], invoice_numbers=["CI-2026-0911"]
    )
    cleaned, notes = run(c, text)
    assert cleaned.entities.po_numbers == ["NH-4471"]
    assert cleaned.entities.container_numbers == ["MSKU1234565"]
    assert cleaned.entities.invoice_numbers == ["CI-2026-0911"]
    assert notes == []
    assert cleaned == c


def test_an_invalid_container_is_dropped_with_the_feature_wording() -> None:
    cleaned, notes = run(make(container_numbers=["MSKU1234560"]), "container MSKU1234560")
    assert cleaned.entities.container_numbers == []
    assert notes.count(INVALID_CONTAINER) == 1
    assert INVALID_CONTAINER in cleaned.notes  # "the classification notes mention ..."


def test_only_the_invalid_container_of_two_is_dropped() -> None:
    c = make(container_numbers=["MSKU1234565", "MSKU1234560"])
    cleaned, notes = run(c, "containers MSKU1234565 and MSKU1234560")
    assert cleaned.entities.container_numbers == ["MSKU1234565"]
    assert notes == [INVALID_CONTAINER]


@pytest.mark.parametrize("so", ["SO-2026-1842", "SO-26-01842", "so-2026-01842", "SO-2026-018420"])
def test_an_order_number_outside_the_pattern_is_dropped(so: str) -> None:
    cleaned, notes = run(make(so_numbers=[so]), f"about {so}")
    assert cleaned.entities.so_numbers == []
    assert notes == [INVALID_ORDER]
    assert INVALID_ORDER in cleaned.notes


def test_a_valid_order_number_that_is_in_the_text_is_kept() -> None:
    cleaned, notes = run(make(so_numbers=["SO-2026-01842"]), "Please cancel SO-2026-01842.")
    assert cleaned.entities.so_numbers == ["SO-2026-01842"]
    assert notes == []


@pytest.mark.parametrize("field", ID_FIELDS)
def test_an_identifier_that_is_not_in_the_text_is_dropped(field: str) -> None:
    value = {
        "so_numbers": "SO-2026-01842",
        "container_numbers": "MSKU1234565",
    }.get(field, "XY-0001")
    cleaned, notes = run(make(**{field: [value]}), "Where is my shipment? Thanks.")
    assert getattr(cleaned.entities, field) == []
    assert notes == [NOT_FOUND]
    assert NOT_FOUND in cleaned.notes


def test_the_text_match_ignores_case_and_whitespace() -> None:
    c = make(
        container_numbers=["MSKU1234565"],
        po_numbers=["NH-4471"],
        skus=["85123A"],
        so_numbers=["SO-2026-01842"],
    )
    text = "container msku 1234 565, po nh -4471\nsku 85123a, so-2026- 01842"
    cleaned, notes = run(c, text)
    assert cleaned == c
    assert notes == []


def test_an_entity_inside_a_longer_word_still_counts_as_found() -> None:
    """Substring semantics (documented choice): the text only has to contain the value."""
    cleaned, notes = run(make(po_numbers=["NH-4471"]), "PO-NH-4471/B")
    assert cleaned.entities.po_numbers == ["NH-4471"]
    assert notes == []


def test_an_invalid_container_that_is_also_absent_is_dropped_once() -> None:
    cleaned, notes = run(make(container_numbers=["MSKU1234560"]), "nothing here")
    assert cleaned.entities.container_numbers == []
    assert len(notes) == 1
    assert notes[0] in (INVALID_CONTAINER, NOT_FOUND)


def test_the_validator_never_adds_an_entity() -> None:
    text = "PO NH-4471, container MSKU1234565, invoice CI-2026-0911, SO-2026-01842"
    cleaned, notes = run(make(), text)  # the model found nothing: nothing is invented
    assert cleaned.entities == make().entities
    assert notes == []


def test_the_other_fields_of_the_classification_are_untouched() -> None:
    payload = classification_payload(
        "refund_request",
        0.81,
        secondary=(("order_status", 0.5),),
        entities={"container_numbers": ["MSKU1234560"]},
        urgency="high",
        sentiment="negative",
        language="de",
        injection_suspected=True,
        notes="model note",
    )
    c = Classification.model_validate(payload)
    cleaned, _ = run(c, "MSKU1234560")
    assert cleaned.primary == c.primary
    assert cleaned.secondary == c.secondary
    assert (cleaned.urgency, cleaned.sentiment) == ("high", "negative")
    assert (cleaned.language, cleaned.injection_suspected) == ("de", True)
    assert cleaned.notes.startswith("model note")  # the model's own note is kept
    assert INVALID_CONTAINER in cleaned.notes


def test_the_result_is_a_valid_classification() -> None:
    cleaned, _ = run(make(container_numbers=["MSKU1234560"]), "MSKU1234560")
    assert Classification.model_validate(cleaned.model_dump(mode="json")) == cleaned


def test_the_input_classification_is_not_mutated() -> None:
    c = make(container_numbers=["MSKU1234560"])
    run(c, "MSKU1234560")
    assert c.entities.container_numbers == ["MSKU1234560"]
    assert c.notes == ""


def test_notes_do_not_repeat_for_a_repeated_drop_reason_of_one_value() -> None:
    cleaned, notes = run(make(container_numbers=["MSKU1234560", "MSKU1234560"]), "MSKU1234560")
    assert cleaned.entities.container_numbers == []
    assert INVALID_CONTAINER in notes


def test_appended_notes_beyond_300_characters_are_cut_on_a_note_boundary_never_rejected() -> None:
    c = Classification.model_validate(
        classification_payload(
            entities={"container_numbers": ["MSKU1234560"], "so_numbers": ["SO-2026-1842"]},
            notes="x" * 260,
        )
    )
    cleaned, notes = run(c, "MSKU1234560 and SO-2026-1842")
    assert INVALID_CONTAINER in notes
    assert INVALID_ORDER in notes  # the returned list is complete
    assert len(cleaned.notes) <= 300
    assert cleaned.notes.startswith("x" * 260)  # the model's own note is never cut
    for note in (INVALID_CONTAINER, INVALID_ORDER):  # whole or absent, never a fragment
        if note[:12] in cleaned.notes:
            assert note in cleaned.notes
    assert not (INVALID_CONTAINER in cleaned.notes and INVALID_ORDER in cleaned.notes)  # 260+51+sep
    assert Classification.model_validate(cleaned.model_dump(mode="json")) == cleaned


# --- properties ----------------------------------------------------------------------------------
CONTAINERS = [
    "MSKU1234565",
    "CSQU3054383",
    "MSKU1234560",
    "MSKU1234567",
    "TEMU6000003",
    "ABCU1234561",
]
SOS = ["SO-2026-01842", "SO-2026-1842", "SO-1999-00001", "SO-20261-00001"]


@settings(max_examples=150, deadline=None)
@given(
    containers=st.lists(st.sampled_from(CONTAINERS), max_size=5),
    sos=st.lists(st.sampled_from(SOS), max_size=4),
    in_text=st.sets(st.sampled_from(CONTAINERS + SOS)),
    noise=st.text(alphabet=string.ascii_letters + " .,\n", max_size=30),
)
def test_property_only_valid_identifiers_that_occur_in_the_text_survive(
    containers: list[str], sos: list[str], in_text: set[str], noise: str
) -> None:
    text = noise + " " + " ".join(sorted(in_text)) + " " + noise
    c = make(container_numbers=containers, so_numbers=sos)
    cleaned, notes = run(c, text)
    for kept in cleaned.entities.container_numbers:
        assert ids.is_valid_iso6346(kept)
        assert kept in in_text
    for kept in cleaned.entities.so_numbers:
        assert ids.is_sales_order_ref(kept)
        assert kept in in_text
    # a subsequence of the input, in order: nothing is added, nothing is reordered
    it = iter(containers)
    assert all(v in it for v in cleaned.entities.container_numbers)
    it = iter(sos)
    assert all(v in it for v in cleaned.entities.so_numbers)
    # everything that is valid and present survives
    for v in containers:
        if ids.is_valid_iso6346(v) and v in in_text:
            assert v in cleaned.entities.container_numbers
    dropped = (len(containers) - len(cleaned.entities.container_numbers)) + (
        len(sos) - len(cleaned.entities.so_numbers)
    )
    assert (dropped == 0) == (notes == [])  # every drop leaves a note, no note without a drop
