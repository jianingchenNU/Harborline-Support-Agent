"""SOP dev tuning 1 (finding 1): `sop_extract` offers each wanted buyer fact as a typed property.

Ruling: "Designed small cases in evals/sop/, one failure mode each; prompt tuned on dev only".
Dev recording (fast model, 9/16): `sop_extract` answered `{"facts": {}}` for every case needing
buyer facts, because `SopExtraction.facts: dict[str, object]` gives a schema with no named
properties, so an empty object is a valid answer.

Interface fixed for the implementer:
- `agent.sop.steps.extraction_schema(wanted: Sequence[str]) -> type[BaseModel]`: the structured
  output the extraction model is given for one call. Its JSON schema (`model_json_schema()`) has
  one top-level property `facts`, an object that names every wanted fact as its own OPTIONAL
  property (nothing required, no unlisted fact, `additionalProperties: false`):
  text facts are strings with a non-empty `description`; `change_lines` is an array of
  {sku: string, new_qty: integer}; `claim_lines` an array of {sku: string, qty_affected:
  integer}. Only the facts in `wanted` are offered. Validation of an answer rejects other names.
- `sop_extract` calls `model.with_structured_output(extraction_schema(wanted))` with the facts
  of THIS call (those the SOP needs and the state does not hold yet);
- `keep_statements` is unchanged (still validates and trims);
- `packages/agent/prompts/sop_extract.md` has version 5.
"""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import BaseModel, ValidationError

from agent.prompt_files import load_prompt
from agent.sop import steps
from policy.sops.registry import BUYER_FACTS

TEXT_FACTS = sorted(BUYER_FACTS - {"change_lines", "claim_lines"})


def facts_schema(wanted: list[str]) -> dict[str, Any]:
    """The JSON schema of the `facts` object (references resolved one level)."""
    schema_type = steps.extraction_schema(wanted)
    assert issubclass(schema_type, BaseModel)
    root = schema_type.model_json_schema()
    return resolve(root, root["properties"]["facts"])


def resolve(root: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
    for option in node.get("allOf", []):
        node = {**node, **option}
    if "$ref" in node:
        name = node["$ref"].rsplit("/", 1)[-1]
        return {**root["$defs"][name], **{k: v for k, v in node.items() if k != "$ref"}}
    return node


def non_null(root: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
    """The schema of an optional property without its `null` alternative."""
    options = [o for o in node.get("anyOf", []) if o.get("type") != "null"]
    inner = options[0] if options else node
    return resolve(root, inner)


def property_schema(wanted: list[str], name: str) -> tuple[dict[str, Any], dict[str, Any]]:
    root = steps.extraction_schema(wanted).model_json_schema()
    facts = resolve(root, root["properties"]["facts"])
    return root, facts["properties"][name]


@given(st.lists(st.sampled_from(sorted(BUYER_FACTS)), unique=True, min_size=1))
@settings(max_examples=60, deadline=None)
def test_exactly_the_wanted_facts_are_named_and_all_optional_and_nothing_else_is_allowed(
    wanted: list[str],
) -> None:
    facts = facts_schema(wanted)
    assert set(facts["properties"]) == set(wanted)
    assert not facts.get("required")
    assert facts["additionalProperties"] is False


def test_the_answer_object_has_the_one_facts_property() -> None:
    root = steps.extraction_schema(["change_kind"]).model_json_schema()
    assert set(root["properties"]) == {"facts"}


@pytest.mark.parametrize("name", TEXT_FACTS)
def test_a_text_fact_is_an_optional_string_with_a_description(name: str) -> None:
    root, prop = property_schema([name], name)
    assert non_null(root, prop)["type"] == "string"
    assert str(prop.get("description") or non_null(root, prop).get("description", "")).strip()


def test_change_lines_is_an_array_of_sku_and_new_qty() -> None:
    root, prop = property_schema(["change_lines"], "change_lines")
    array = non_null(root, prop)
    assert array["type"] == "array"
    item = resolve(root, array["items"])
    assert {k: resolve(root, v)["type"] for k, v in item["properties"].items()} == {
        "sku": "string",
        "new_qty": "integer",
    }
    assert item["additionalProperties"] is False


def test_claim_lines_is_an_array_of_sku_and_qty_affected() -> None:
    root, prop = property_schema(["claim_lines"], "claim_lines")
    array = non_null(root, prop)
    assert array["type"] == "array"
    item = resolve(root, array["items"])
    assert {k: resolve(root, v)["type"] for k, v in item["properties"].items()} == {
        "sku": "string",
        "qty_affected": "integer",
    }
    assert item["additionalProperties"] is False


def test_an_answer_may_leave_every_fact_out() -> None:
    schema = steps.extraction_schema(["claim_type"])
    schema.model_validate({"facts": {}})
    schema.model_validate({"facts": {"claim_type": "damage"}})


@given(
    wanted=st.lists(st.sampled_from(sorted(BUYER_FACTS)), unique=True, min_size=1),
    extra=st.dictionaries(
        st.text(min_size=1, max_size=20), st.one_of(st.text(), st.integers(), st.none()), max_size=5
    ),
)
@settings(max_examples=60, deadline=None)
def test_unasked_names_of_an_answer_are_dropped_and_never_reach_the_facts(
    wanted: list[str], extra: dict[str, Any]
) -> None:
    """Decision B: the schema OFFERED stays strict (see the schema tests above), but an answer
    that carries names nobody asked for is not rejected: they are dropped on validation."""
    schema = steps.extraction_schema(wanted)
    unasked = {k: v for k, v in extra.items() if k not in wanted}
    asked = {name: "stated" for name in wanted if name not in ("change_lines", "claim_lines")}
    parsed = schema.model_validate({"facts": {**unasked, **asked}})
    kept = parsed.model_dump(exclude_none=True)["facts"]
    assert set(kept) <= set(wanted)
    assert kept == asked
    assert not set(unasked) & set(kept)


def test_a_known_but_unasked_fact_is_dropped_with_its_value() -> None:
    parsed = steps.extraction_schema(["claim_type"]).model_validate(
        {"facts": {"claim_type": "damage", "refund_reason": "SECRET-VALUE", "stated_amount": 9}}
    )
    assert parsed.model_dump(exclude_none=True)["facts"] == {"claim_type": "damage"}
    assert "SECRET-VALUE" not in str(parsed.model_dump())


def test_typed_lines_reject_wrong_types() -> None:
    schema = steps.extraction_schema(["change_lines"])
    schema.model_validate({"facts": {"change_lines": [{"sku": "A-1", "new_qty": 5}]}})
    with pytest.raises(ValidationError):
        schema.model_validate({"facts": {"change_lines": [{"sku": "A-1", "new_qty": "five"}]}})


def test_keep_statements_still_trims_and_drops_what_was_not_asked() -> None:
    kept = steps.keep_statements(
        {
            "change_kind": "  qty  ",
            "refund_reason": "x",
            "change_lines": [{"sku": "A", "new_qty": 2}],
        },
        ["change_kind", "change_lines"],
    )
    assert kept["change_kind"] == "qty"
    assert "refund_reason" not in kept
    assert kept["change_lines"] == [{"sku": "A", "new_qty": 2}]


def test_the_extract_prompt_is_version_5() -> None:
    assert load_prompt("sop_extract").version.split()[0] == "5"
