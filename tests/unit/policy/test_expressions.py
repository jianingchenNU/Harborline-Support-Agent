"""Expression language: own parser/interpreter, no eval. Exercised through tiny policy files."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from policy_testkit import (
    FALLBACK,
    P,
    cancellation,
    claims,
    compute_rule,
    eur,
    evaluate,
    rule,
    write_policy,
)

from common.money import Money


def _fires(tmp_path: Path, expr: str, facts: Any = None) -> bool:
    path = write_policy(tmp_path / "p.yaml", rule("R-X", expr) + FALLBACK)
    reg = P.PolicyRegistry.from_dir(tmp_path)
    verdict = evaluate("cancellation", facts or cancellation(), registry=reg)
    return verdict.decision == "reject" and "R-X" in verdict.rule_ids and path.exists()


def _computed(tmp_path: Path, policy_id: str, facts: Any, **names: str) -> dict[str, Any]:
    write_policy(tmp_path / "p.yaml", compute_rule("R-C", **names) + FALLBACK, policy_id=policy_id)
    reg = P.PolicyRegistry.from_dir(tmp_path)
    return evaluate(policy_id, facts, registry=reg).computed


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("1 + 2 == 3", True),
        ("10 - 3 - 2 == 5", True),  # left associative
        ("1 + 2 == 3 and 4 - 1 == 3", True),
        ("1 == 2 or 2 == 2 and 3 == 3", True),  # and binds tighter than or
        ("1 == 1 or 1 == 2 and 1 == 2", True),  # (a or (b and c)), not ((a or b) and c)
        ("not 1 == 2", True),  # not binds looser than comparison
        ("not 1 == 1 or 2 == 2", True),  # (not (1==1)) or (2==2)
        ("not (1 == 1 or 2 == 2)", False),
        ("(1 == 1 or 1 == 2) and 1 == 2", False),
        ("'a' in ['a', 'b']", True),
        ("'c' in ['a', 'b']", False),
        ("'c' not in ['a', 'b']", True),
        ("order_status in ['IN_PRODUCTION', 'ON_HOLD']", True),
        ("order_status not in ['IN_PRODUCTION']", False),
        ("order_status == 'IN_PRODUCTION'", True),
        ("order_status != 'IN_PRODUCTION'", False),
        ("2 < 3 and 3 <= 3 and 4 > 3 and 3 >= 3", True),
        ("0.1 + 0.2 == 0.3", True),  # decimal literals, never float
        ("min(3, 5) == 3", True),
        ("'x' in buyer_flags", False),
        ("sender_verified", True),
        ("not sender_verified", False),
    ],
)
def test_boolean_and_comparison_semantics(tmp_path: Path, expr: str, expected: bool) -> None:
    assert _fires(tmp_path, expr) is expected


def test_in_over_fact_list(tmp_path: Path) -> None:
    facts = cancellation(buyer_flags=["vip", "credit_hold"])
    assert _fires(tmp_path, "'credit_hold' in buyer_flags", facts)
    assert not _fires(tmp_path, "'blocked' in buyer_flags", facts)


def test_and_or_short_circuit_protects_none_operands(tmp_path: Path) -> None:
    """`claim_type == 'damage' and days_between(delivered_at, ...)` must not evaluate the call
    for non-damage claims whose delivered_at is None (overpayment)."""
    write_policy(
        tmp_path / "p.yaml",
        rule(
            "R-X",
            "claim_type == 'damage' and days_between(delivered_at, reported_at) > 7",
        )
        + FALLBACK,
        policy_id="claims_refunds",
    )
    reg = P.PolicyRegistry.from_dir(tmp_path)
    verdict = evaluate(
        "claims_refunds", claims(claim_type="overpayment", delivered_at=None), registry=reg
    )
    assert verdict.decision == "needs_info"
    assert "R-X" not in verdict.rule_ids


def test_money_arithmetic_and_compare(tmp_path: Path) -> None:
    c = _computed(
        tmp_path,
        "cancellation",
        cancellation(affected_lines_value=eur("10.50")),
        double="affected_lines_value + affected_lines_value",
        zero="affected_lines_value - affected_lines_value",
    )
    assert c["double"] == eur("21.00")
    assert c["zero"] == eur("0.00")
    assert isinstance(c["double"], Money)


def test_money_minus_and_equality_in_conditions(tmp_path: Path) -> None:
    assert _fires(
        tmp_path,
        "affected_lines_value + affected_lines_value - affected_lines_value"
        " == affected_lines_value",
    )
    assert _fires(tmp_path, "affected_lines_value > affected_lines_value - affected_lines_value")


def test_currency_mismatch_is_policy_error(tmp_path: Path) -> None:
    write_policy(
        tmp_path / "p.yaml",
        compute_rule("R-C", eligible_amount="min(requested_amount, affected_lines_value)")
        + FALLBACK,
        policy_id="claims_refunds",
    )
    reg = P.PolicyRegistry.from_dir(tmp_path)
    facts = claims(affected_lines_value=Money.from_decimal("96.00", "USD"))
    with pytest.raises(P.PolicyError):
        evaluate("claims_refunds", facts, registry=reg)


def test_days_between_is_signed_whole_days(tmp_path: Path) -> None:
    c = _computed(
        tmp_path,
        "claims_refunds",
        claims(),
        d="days_between(delivered_at, reported_at)",
        back="days_between(reported_at, delivered_at)",
    )
    assert c["d"] == 3
    assert c["back"] == -3


def test_usd_converts_with_fx_snapshot_exactly(tmp_path: Path) -> None:
    c = _computed(
        tmp_path, "claims_refunds", claims(), v="usd(requested_amount)", w="usd(paid_amount)"
    )
    assert c["v"] == Decimal("103.68")  # 96.00 EUR x 1.08
    assert c["w"] == Decimal("19872.00")
    assert isinstance(c["v"], Decimal)


def test_usd_threshold_means_usd_major_units(tmp_path: Path) -> None:
    facts = claims(requested_amount=eur("185.18"), fx_to_usd=Decimal("1.08"))  # USD 200.0 (rnd)
    # 185.18 * 1.08 = 199.9944 <= 200 ; 185.19 * 1.08 = 200.0052 > 200
    write_policy(
        tmp_path / "p.yaml",
        rule("R-X", "usd(requested_amount) <= 200") + FALLBACK,
        policy_id="claims_refunds",
    )
    reg = P.PolicyRegistry.from_dir(tmp_path)
    assert "R-X" in evaluate("claims_refunds", facts, registry=reg).rule_ids
    over = claims(requested_amount=eur("185.19"))
    assert "R-X" not in evaluate("claims_refunds", over, registry=reg).rule_ids


def test_usd_respects_currency_exponent(tmp_path: Path) -> None:
    jpy = Money.from_decimal("1000", "JPY")
    facts = cancellation(affected_lines_value=jpy, fx_to_usd=Decimal("0.0065"))
    c = _computed(tmp_path, "cancellation", facts, v="usd(affected_lines_value)")
    assert c["v"] == Decimal("6.5")


def test_min_on_money_and_numbers(tmp_path: Path) -> None:
    c = _computed(
        tmp_path,
        "claims_refunds",
        claims(requested_amount=eur("5000.00"), affected_lines_value=eur("96.00")),
        m="min(requested_amount, affected_lines_value)",
        n="min(7, 3)",
    )
    assert c["m"] == eur("96.00")
    assert c["n"] == 3


@pytest.mark.parametrize(
    ("minor", "pct", "expected_minor"),
    [
        (100_000, 15, 15_000),
        (10, 15, 2),  # 1.5 -> 2 (half-up, not banker's)
        (30, 15, 5),  # 4.5 -> 5 (banker's would give 4)
        (1234, 15, 185),  # 185.1 -> 185
        (0, 15, 0),
    ],
)
def test_pct_rounds_half_up_to_minor_unit(
    tmp_path: Path, minor: int, pct: int, expected_minor: int
) -> None:
    facts = cancellation(affected_lines_value=Money(amount_minor=minor, currency="EUR"))
    c = _computed(tmp_path, "cancellation", facts, fee=f"pct(affected_lines_value, {pct})")
    assert c["fee"] == Money(amount_minor=expected_minor, currency="EUR")


def test_compute_names_visible_to_later_rules_and_computed_dict(tmp_path: Path) -> None:
    rules = (
        compute_rule("R-C1", base="affected_lines_value")
        + compute_rule("R-C2", twice="base + base")
        + rule("R-X", "twice > base")
        + FALLBACK
    )
    write_policy(tmp_path / "p.yaml", rules)
    reg = P.PolicyRegistry.from_dir(tmp_path)
    v = evaluate("cancellation", cancellation(), registry=reg)
    assert v.rule_ids[:3] == ("R-C1", "R-C2", "R-X")
    assert v.computed["twice"] == eur("2000.00")


@pytest.mark.parametrize(
    "expr",
    [
        "__import__('os').system('touch pwned')",
        "open('/etc/passwd')",
        "().__class__",
        "order_status.__class__",
        "[x for x in buyer_flags]",
        "lambda: 1",
        "exec('1')",
        "eval('1')",
        "1; 2",
        "order_status ==",
        "(1 == 1",
        "'unterminated",
        "1 === 1",
    ],
)
def test_non_language_text_is_rejected_at_load_without_executing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, expr: str
) -> None:
    monkeypatch.chdir(tmp_path)
    write_policy(tmp_path / "p.yaml", rule("R-EVIL", expr) + FALLBACK)
    with pytest.raises(P.PolicyError) as err:
        P.load_policy(tmp_path / "p.yaml")
    assert "R-EVIL" in str(err.value)
    assert not (tmp_path / "pwned").exists()


def test_unknown_function_names_the_rule(tmp_path: Path) -> None:
    write_policy(tmp_path / "p.yaml", rule("R-FN", "frobnicate(1) == 1") + FALLBACK)
    with pytest.raises(P.PolicyError) as err:
        P.load_policy(tmp_path / "p.yaml")
    assert "R-FN" in str(err.value)
    assert "frobnicate" in str(err.value)


def test_unknown_identifier_names_the_rule(tmp_path: Path) -> None:
    write_policy(tmp_path / "p.yaml", rule("R-ID", "no_such_field == 1") + FALLBACK)
    with pytest.raises(P.PolicyError) as err:
        P.load_policy(tmp_path / "p.yaml")
    assert "R-ID" in str(err.value)
    assert "no_such_field" in str(err.value)


def test_compute_name_is_not_visible_to_earlier_rules(tmp_path: Path) -> None:
    rules = rule("R-EARLY", "later > 0") + compute_rule("R-C", later="1") + FALLBACK
    write_policy(tmp_path / "p.yaml", rules)
    with pytest.raises(P.PolicyError) as err:
        P.load_policy(tmp_path / "p.yaml")
    assert "R-EARLY" in str(err.value)


def test_facts_of_other_policy_are_unknown_identifiers(tmp_path: Path) -> None:
    # claim_type belongs to ClaimsRefundsFacts, not CancellationFacts
    write_policy(tmp_path / "p.yaml", rule("R-X", "claim_type == 'damage'") + FALLBACK)
    with pytest.raises(P.PolicyError):
        P.load_policy(tmp_path / "p.yaml")


def test_wrong_function_arity_is_load_error(tmp_path: Path) -> None:
    write_policy(tmp_path / "p.yaml", rule("R-AR", "usd() == 1") + FALLBACK)
    with pytest.raises(P.PolicyError) as err:
        P.load_policy(tmp_path / "p.yaml")
    assert "R-AR" in str(err.value)
