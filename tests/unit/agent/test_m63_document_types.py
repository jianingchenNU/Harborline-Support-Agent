"""M6.3: `document_types_of`, the codes a buyer asks for (features/05 L2: "BL_COPY" and "PL"),
pure. The SOP proposes one `send_document` per code, each with its own idempotency key."""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from agent.sop.facts import DOCUMENT_TYPES, document_type_of
from fakes.m63_env import Late

facts = Late("agent.sop.facts")


def document_types_of(value: object) -> list[str]:
    return list(facts.document_types_of(value))


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("BL_COPY", ["BL_COPY"]),
        ("BL_COPY, PL", ["BL_COPY", "PL"]),
        ("BL_COPY and PL", ["BL_COPY", "PL"]),
        ("PL & BL_COPY", ["PL", "BL_COPY"]),
        ("CI PL", ["CI", "PL"]),
        ("PL, PL, CI", ["PL", "CI"]),
        ("ci, pl", ["CI", "PL"]),
        ("BL_COPY, NOT_A_DOC", ["BL_COPY"]),
        ("", []),
        (None, []),
        (7, []),
    ],
)
def test_the_codes_named_in_order_once_each(value: object, expected: list[str]) -> None:
    assert document_types_of(value) == expected


def test_one_code_agrees_with_the_single_code_reader() -> None:
    for code in sorted(DOCUMENT_TYPES):
        assert document_types_of(code) == [code]
        assert document_type_of(code) == code


@settings(max_examples=100, deadline=None)
@given(
    st.lists(st.sampled_from(sorted(DOCUMENT_TYPES)), max_size=6),
    st.sampled_from([", ", " and ", " & "]),
)
def test_a_joined_list_comes_back_deduplicated_in_order(codes: list[str], joiner: str) -> None:
    assert document_types_of(joiner.join(codes)) == list(dict.fromkeys(codes))
