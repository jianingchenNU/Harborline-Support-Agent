# ruff: noqa: RUF001
"""Pure helpers of fakes/kb_docs.py: extractor, scanner, consistency, front matter.

These tests need no kb/ directory and must pass before any document is written.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from fakes.kb_docs import (
    KbFormatError,
    UnknownRuleError,
    check_engine_entry,
    collapse_ws,
    escalate_wording_problems,
    expression_values,
    internal_figures,
    load_documents,
    load_policies,
    missing_status_phrases,
    rule_decision,
    rule_values,
    scan_numbers,
    split_front_matter,
    statuses_in_expression,
    statuses_with_resolution,
    uncovered_hits,
)

# ---------------------------------------------------------------- extractor


def test_expression_days_between() -> None:
    e = "claim_type == 'damage' and days_between(delivered_at, reported_at) > 7"
    assert expression_values(e) == {(7, "days")}


def test_expression_pct() -> None:
    assert expression_values("pct(affected_lines_value, 15)") == {(15, "percent")}


def test_expression_usd() -> None:
    e = "usd(eligible_amount) <= 200 and usd(auto_approved_last_30d + eligible_amount) <= 600"
    assert expression_values(e) == {(200, "USD"), (600, "USD")}
    assert expression_values("usd(eligible_amount) > 2000") == {(2000, "USD")}


def test_expression_without_numbers_in_unit_position() -> None:
    assert expression_values("order_status in ['SHIPPED', 'ARRIVED']") == set()
    assert expression_values("requested_amount > affected_lines_value") == set()


def test_real_policy_rules_give_the_documented_values() -> None:
    pol = load_policies()
    assert rule_values(pol, "claims_refunds", "CLM-WINDOW-DAMAGE-7D") == {(7, "days")}
    assert rule_values(pol, "claims_refunds", "CLM-WINDOW-SHORTAGE-14D") == {(14, "days")}
    assert rule_values(pol, "claims_refunds", "CLM-WINDOW-QUALITY-30D") == {(30, "days")}
    assert rule_values(pol, "cancellation", "CXL-FEE") == {(15, "percent")}
    assert rule_values(pol, "claims_refunds", "CLM-EVIDENCE-PHOTOS") == set()
    assert rule_values(pol, "order_change", "CHG-TOO-LATE") == set()


def _entry(rule: str, value: Any, unit: str, policy: str = "claims_refunds") -> dict[str, Any]:
    return {
        "id": "x",
        "class": "engine",
        "source": {"policy": policy, "rule": rule},
        "values": [{"value": value, "unit": unit}],
    }


def test_consistent_entry_has_no_problem() -> None:
    pol = load_policies()
    assert check_engine_entry(_entry("CLM-WINDOW-DAMAGE-7D", 7, "days"), pol) == []


def test_rule_changed_from_7_to_8_is_a_mismatch() -> None:
    pol = copy.deepcopy(load_policies())
    for r in pol["claims_refunds"]["rules"]:
        if r["id"] == "CLM-WINDOW-DAMAGE-7D":
            r["when"] = r["when"].replace("> 7", "> 8")
    problems = check_engine_entry(_entry("CLM-WINDOW-DAMAGE-7D", 7, "days"), pol)
    assert len(problems) == 1
    assert "7" in problems[0]
    assert check_engine_entry(_entry("CLM-WINDOW-DAMAGE-7D", 8, "days"), pol) == []


def test_wrong_unit_is_a_mismatch() -> None:
    pol = load_policies()
    assert check_engine_entry(_entry("CLM-WINDOW-DAMAGE-7D", 7, "business_days"), pol)
    assert check_engine_entry(_entry("CXL-FEE", 15, "days", "cancellation"), pol)
    assert check_engine_entry(_entry("CXL-FEE", 15, "percent", "cancellation"), pol) == []


def test_non_integer_engine_value_is_a_problem() -> None:
    pol = load_policies()
    assert check_engine_entry(_entry("CLM-WINDOW-DAMAGE-7D", "7", "days"), pol)
    assert check_engine_entry(_entry("CLM-WINDOW-DAMAGE-7D", "5-10", "days"), pol)


def test_unknown_rule_or_policy_is_an_error() -> None:
    pol = load_policies()
    with pytest.raises(UnknownRuleError):
        check_engine_entry(_entry("CLM-NO-SUCH-RULE", 7, "days"), pol)
    with pytest.raises(UnknownRuleError):
        check_engine_entry(_entry("CLM-WINDOW-DAMAGE-7D", 7, "days", "no_such_policy"), pol)


# ---------------------------------------------------------------- scanner

HITS = [
    "The credit note limit is USD 500 per claim.",
    "Claims up to $500 are handled quickly.",
    "A balance of EUR 1,000 is due.",
    "Pay 500 USD in advance.",
    "A fee of 15% applies.",
    "A fee of 15 % applies.",
    "A fee of 15 percent applies.",
    "A fee of 7.5 per cent applies.",
    "Refunds take 5–10 business days.",
    "Refunds take 5-10 business days.",
    "Refunds take 5 to 10 business days.",
    "Reply within seven days.",
    "Reply within three working days.",
    "Lead time is 2 weeks.",
    "Valid for 12 months.",
    "Valid for one year.",
    "Answers within 24 hours.",
    "The old 10-day window.",
    "Within 1 day.",
]

NON_HITS = [
    "Rules follow Incoterms® 2020 paraphrased.",
    "Heading under HS code 6912.00 for ceramic tableware.",
    "Standard EN 71 for toys.",
    "SKU 12345 and PO 99871.",
    "Business hours start at 09:00 Asia/Shanghai.",
    "Up to 3 SKUs are free.",
    "Version v5 effective 2026-10-01.",
    "Reply HUMAN to reach a person.",
    "Chunk 5 of 10 and page 3.",
    "Monday to Friday.",
]


@pytest.mark.parametrize("text", HITS)
def test_scanner_finds(text: str) -> None:
    assert scan_numbers(text), text


@pytest.mark.parametrize("text", NON_HITS)
def test_scanner_ignores(text: str) -> None:
    assert scan_numbers(text) == [], (text, scan_numbers(text))


def test_scanner_matches_the_whole_range_with_an_en_dash() -> None:
    (hit,) = scan_numbers("Refunds take 5–10 business days after approval.")
    assert hit.text == "5–10 business days"
    assert hit.kind == "duration"


def test_scanner_matches_amount_without_trailing_punctuation() -> None:
    (hit,) = scan_numbers("Credit notes below USD 500, normally.")
    assert hit.text == "USD 500"


def test_scanner_reports_the_file_line() -> None:
    body = "Intro.\n\nSecond paragraph with 15% inside.\n"
    (hit,) = scan_numbers(body, body_line_offset=10)
    assert hit.line == 13


def test_uncovered_hits_respect_wording_span_across_line_breaks() -> None:
    body = "Refunds are normally paid within\n5-10 business days after approval.\nAlso 15% fee."
    wording = "Refunds are normally paid within 5-10 business days after approval."
    missed = uncovered_hits(body, [wording])
    assert [h.text for h in missed] == ["15%"]


def test_uncovered_hits_range_must_lie_fully_inside_the_wording() -> None:
    body = "Refunds take 5-10 business days."
    assert uncovered_hits(body, ["Refunds take 5-10 business days."]) == []
    assert [h.text for h in uncovered_hits(body, ["Refunds take 5-10"])] == ["5-10 business days"]


@given(st.integers(min_value=1, max_value=999), st.sampled_from(["day", "week", "month", "hour"]))
def test_property_any_count_of_a_unit_is_found_and_covered_by_its_wording(
    n: int, unit: str
) -> None:
    phrase = f"within {n} {unit}s of delivery"
    body = f"Intro text.\n\nYou must report {phrase}.\n"
    assert [h.text for h in scan_numbers(body)] == [f"{n} {unit}s"]
    assert uncovered_hits(body, [f"You must report {phrase}."]) == []
    assert len(uncovered_hits(body, ["Intro text."])) == 1


@given(st.text(alphabet="abcdefghijklmnopqrstuvwxyz .,\n", max_size=200))
def test_property_text_without_digits_or_symbols_has_no_numeric_hits_but_number_words(
    text: str,
) -> None:
    for hit in scan_numbers(text):
        assert hit.kind == "duration"  # only spelled-out numbers can hit in digit-free text


def test_collapse_ws() -> None:
    assert collapse_ws("a \n  b\tc ") == "a b c"


# ---------------------------------------------------------------- internal figures


@pytest.mark.parametrize(
    "text",
    [
        "up to USD 200",
        "up to $200 per claim",
        "200 USD",
        "above USD 2,000",
        "USD 2000",
        "2,000 USD",
        "the auto-approve band",
        "auto approval applies",
        "on the allowlist",
        "approval band",
        "auto-execution",
    ],
)
def test_internal_figures_detected(text: str) -> None:
    assert internal_figures(text), text


@pytest.mark.parametrize(
    "text",
    ["USD 500", "USD 1,200", "USD 20000", "EUR 2,0001", "approved by us", "30 days", "2,000 units"],
)
def test_internal_figures_not_detected(text: str) -> None:
    assert internal_figures(text) == [], text


# ---------------------------------------------------------------- front matter


def test_front_matter_parses() -> None:
    meta, body, offset = split_front_matter("---\na: 1\nb: [x]\n---\n# T\n\ntext\n")
    assert meta == {"a": 1, "b": ["x"]}
    assert body.startswith("# T")
    assert offset == 4


@pytest.mark.parametrize("text", ["no fence\n", "---\na: 1\nno close\n", "---\n- a\n- b\n---\nx"])
def test_front_matter_errors(text: str) -> None:
    with pytest.raises(KbFormatError):
        split_front_matter(text)


def test_load_documents_on_an_empty_directory_fails(tmp_path: Any) -> None:
    with pytest.raises(AssertionError, match="kb/ has no documents"):
        load_documents(tmp_path)


# ---------------------------------------------------------------- owner review 2026-12-17

_MINI: dict[str, dict[str, Any]] = {
    "p": {
        "policy_id": "p",
        "rules": [
            {"id": "A", "when": "not sender_verified", "then": {"decision": "escalate"}},
            {
                "id": "B",
                "when": "order_status in ['IN_PRODUCTION', 'READY_TO_SHIP']",
                "then": {"decision": "needs_approval", "resolution": "cancel_with_fee"},
            },
            {
                "id": "C",
                "when": "order_status == 'ON_HOLD'",
                "then": {"decision": "needs_approval", "resolution": "cancel_with_fee"},
            },
            {
                "id": "D",
                "when": "order_status == 'PENDING_DEPOSIT'",
                "then": {"decision": "auto_approve", "resolution": "cancel_without_fee"},
            },
            {"id": "E", "compute": {"fee": "pct(x, 15)"}},
        ],
    }
}


def test_statuses_in_expression() -> None:
    assert statuses_in_expression("order_status == 'ON_HOLD'") == {"ON_HOLD"}
    assert statuses_in_expression("order_status in ['A_B', 'C']") == {"A_B", "C"}
    assert statuses_in_expression("not sender_verified") == set()


def test_statuses_with_resolution_inline() -> None:
    assert statuses_with_resolution(_MINI, "p", "cancel_with_fee") == {
        "IN_PRODUCTION",
        "READY_TO_SHIP",
        "ON_HOLD",
    }
    assert statuses_with_resolution(_MINI, "p", "cancel_without_fee") == {"PENDING_DEPOSIT"}
    assert statuses_with_resolution(_MINI, "p", "nothing") == set()
    with pytest.raises(UnknownRuleError):
        statuses_with_resolution(_MINI, "nope", "cancel_with_fee")


def test_statuses_with_resolution_on_the_real_cancellation_policy() -> None:
    assert statuses_with_resolution(load_policies(), "cancellation", "cancel_with_fee") == {
        "IN_PRODUCTION",
        "READY_TO_SHIP",
        "ON_HOLD",
    }


def test_rule_decision() -> None:
    assert rule_decision(_MINI, "p", "A") == "escalate"
    assert rule_decision(_MINI, "p", "E") is None
    with pytest.raises(UnknownRuleError):
        rule_decision(_MINI, "p", "ZZ")
    assert rule_decision(load_policies(), "claims_refunds", "CLM-SENDER-VERIFIED") == "escalate"
    assert rule_decision(load_policies(), "cancellation", "CXL-AFTER-SHIPPING") == "reject"


def test_missing_status_phrases_can_fail() -> None:
    both = {"IN_PRODUCTION", "ON_HOLD"}
    assert missing_status_phrases("a fee applies in production or on hold", both) == []
    assert len(missing_status_phrases("a fee applies in production", both)) == 1
    # a status without a phrase mapping fails, so a new policy status cannot slip through
    assert missing_status_phrases("anything", {"BRAND_NEW"})


def test_escalate_wording_check_can_fail() -> None:
    old = "We can only act on a claim from a registered contact of the buying company."
    assert escalate_wording_problems(old)
    new = (
        "Claims must come from a registered contact; a message from another address is "
        "checked by our staff before anything is done."
    )
    assert escalate_wording_problems(new) == []
    assert escalate_wording_problems("It is checked by our staff but we cannot do it.")
    assert escalate_wording_problems("A request is reviewed by our team first.") == []
    assert escalate_wording_problems("We refuse it. It is reviewed by our team.")
    assert escalate_wording_problems("Nothing happens.")
