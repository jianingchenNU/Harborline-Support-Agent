"""Loader validation (fail fast, PolicyError naming the offending rule) and policy_version."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

import pytest
from policy_testkit import FALLBACK, P, cancellation, evaluate, policies_dir, rule, write_policy

GOOD = rule("R-A", "not sender_verified", "{ decision: escalate, reason: x }") + FALLBACK

TEST_OK = (
    "tests:\n"
    "  - name: pending deposit\n"
    "    facts: { order_status: PENDING_DEPOSIT, affected_lines_value: 'EUR 10.00',\n"
    "             buyer_flags: [], sender_verified: true, fx_to_usd: '1.08' }\n"
    "    expect: { decision: needs_info, rule_ids_include: [R-FALLBACK] }\n"
)
TEST_BAD = TEST_OK.replace("decision: needs_info", "decision: reject")


def _load(tmp_path: Path, text_rules: str = GOOD, **kw: str) -> Any:
    return P.load_policy(write_policy(tmp_path / "p.yaml", text_rules, **kw))


def test_valid_policy_loads(tmp_path: Path) -> None:
    pol = _load(tmp_path)
    assert pol.policy_id == "cancellation"


def test_unknown_top_level_key(tmp_path: Path) -> None:
    with pytest.raises(P.PolicyError, match="surprise"):
        _load(tmp_path, extra_top="surprise: 1\n")


def test_unknown_rule_key(tmp_path: Path) -> None:
    bad = (
        '  - id: R-KEY\n    when: "not sender_verified"\n    bogus: 1\n'
        "    then: { decision: reject }\n"
    )
    with pytest.raises(P.PolicyError, match="R-KEY"):
        _load(tmp_path, bad + FALLBACK)


def test_unknown_key_inside_then(tmp_path: Path) -> None:
    bad = rule("R-THEN", "not sender_verified", "{ decision: reject, wat: 1 }")
    with pytest.raises(P.PolicyError, match="R-THEN"):
        _load(tmp_path, bad + FALLBACK)


def test_duplicate_rule_ids(tmp_path: Path) -> None:
    dup = rule("R-DUP", "not sender_verified") + rule("R-DUP", "sender_verified")
    with pytest.raises(P.PolicyError, match="R-DUP"):
        _load(tmp_path, dup + FALLBACK)


def test_unknown_approver(tmp_path: Path) -> None:
    bad = rule("R-APP", "sender_verified", "{ decision: needs_approval, approvers: [ceo] }")
    with pytest.raises(P.PolicyError, match="R-APP"):
        _load(tmp_path, bad + FALLBACK)


def test_unknown_approver_in_modifier(tmp_path: Path) -> None:
    bad = (
        '  - id: R-MOD\n    kind: approver_modifier\n    when: "sender_verified"\n'
        "    then: { add_approvers: [ceo] }\n"
    )
    with pytest.raises(P.PolicyError, match="R-MOD"):
        _load(tmp_path, bad + FALLBACK)


@pytest.mark.parametrize("approver", ["supervisor", "finance"])
def test_allowed_approvers(tmp_path: Path, approver: str) -> None:
    ok = rule(
        "R-APP", "sender_verified", f"{{ decision: needs_approval, approvers: [{approver}] }}"
    )
    _load(tmp_path, ok + FALLBACK)


def test_unknown_decision(tmp_path: Path) -> None:
    bad = rule("R-DEC", "sender_verified", "{ decision: maybe }")
    with pytest.raises(P.PolicyError, match="R-DEC"):
        _load(tmp_path, bad + FALLBACK)


@pytest.mark.parametrize(
    "decision", ["auto_approve", "needs_approval", "reject", "needs_info", "escalate"]
)
def test_allowed_decisions(tmp_path: Path, decision: str) -> None:
    ok = rule("R-DEC", "sender_verified", f"{{ decision: {decision} }}")
    _load(tmp_path, ok + FALLBACK)


def test_evaluation_mode_must_be_first_terminal_match(tmp_path: Path) -> None:
    with pytest.raises(P.PolicyError, match="all_match"):
        _load(tmp_path, evaluation="all_match")


def test_syntax_error_names_rule(tmp_path: Path) -> None:
    with pytest.raises(P.PolicyError, match="R-SYN"):
        _load(tmp_path, rule("R-SYN", "order_status ==") + FALLBACK)


def test_unknown_policy_id_has_no_facts_model(tmp_path: Path) -> None:
    with pytest.raises(P.PolicyError):
        _load(tmp_path, policy_id="not_a_policy")


def test_rule_without_when_or_compute_is_invalid(tmp_path: Path) -> None:
    with pytest.raises(P.PolicyError, match="R-EMPTY"):
        _load(tmp_path, "  - id: R-EMPTY\n    then: { decision: reject }\n" + FALLBACK)


def test_missing_file_and_bad_yaml(tmp_path: Path) -> None:
    with pytest.raises((P.PolicyError, FileNotFoundError)):
        P.load_policy(tmp_path / "nope.yaml")
    (tmp_path / "bad.yaml").write_text("rules: [unclosed\n")
    with pytest.raises(P.PolicyError):
        P.load_policy(tmp_path / "bad.yaml")


def test_inline_tests_that_pass_load(tmp_path: Path) -> None:
    _load(tmp_path, tests=TEST_OK)


def test_failing_inline_test_fails_the_load(tmp_path: Path) -> None:
    with pytest.raises(P.PolicyError, match="pending deposit"):
        _load(tmp_path, tests=TEST_BAD)


def test_failing_inline_approver_expectation(tmp_path: Path) -> None:
    tests = TEST_OK.replace(
        "expect: { decision: needs_info,", "expect: { decision: needs_info, approvers: [finance],"
    )
    with pytest.raises(P.PolicyError):
        _load(tmp_path, tests=tests)


def test_registry_from_dir_loads_every_file_and_fails_fast(tmp_path: Path) -> None:
    write_policy(tmp_path / "a.yaml", GOOD)
    write_policy(
        tmp_path / "b.yaml", rule("R-BAD", "nope == 1") + FALLBACK, policy_id="claims_refunds"
    )
    with pytest.raises(P.PolicyError, match="R-BAD"):
        P.PolicyRegistry.from_dir(tmp_path)


def test_registry_evaluate_uses_given_registry(tmp_path: Path) -> None:
    write_policy(tmp_path / "a.yaml", GOOD)
    reg = P.PolicyRegistry.from_dir(tmp_path)
    v = evaluate("cancellation", cancellation(sender_verified=False), registry=reg)
    assert v.decision == "escalate"
    assert v.rule_ids == ("R-A",)
    assert v.policy_id == "cancellation"


def test_unknown_policy_id_at_evaluate(tmp_path: Path) -> None:
    write_policy(tmp_path / "a.yaml", GOOD)
    reg = P.PolicyRegistry.from_dir(tmp_path)
    with pytest.raises(P.PolicyError):
        evaluate("nonexistent", cancellation(), registry=reg)


def test_policy_version_is_declared_plus_content_hash(tmp_path: Path) -> None:
    path = write_policy(tmp_path / "p.yaml", GOOD, version="2026.12.1")
    pol = P.load_policy(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    assert pol.policy_version == f"2026.12.1+{digest}"
    assert re.fullmatch(r"2026\.12\.1\+[0-9a-f]{12}", pol.policy_version)


def test_policy_version_changes_with_any_byte_change(tmp_path: Path) -> None:
    path = write_policy(tmp_path / "p.yaml", GOOD)
    v1 = P.load_policy(path).policy_version
    path.write_text(path.read_text() + "# comment\n")
    v2 = P.load_policy(path).policy_version
    assert v1 != v2
    assert v1.split("+")[0] == v2.split("+")[0] == "t.1"


def test_verdict_carries_policy_version(tmp_path: Path) -> None:
    path = write_policy(tmp_path / "p.yaml", GOOD)
    reg = P.PolicyRegistry.from_dir(tmp_path)
    v = evaluate("cancellation", cancellation(), registry=reg)
    assert v.policy_version == P.load_policy(path).policy_version


def test_wrong_facts_type_for_policy(tmp_path: Path) -> None:
    from policy_testkit import claims

    write_policy(tmp_path / "p.yaml", GOOD)
    reg = P.PolicyRegistry.from_dir(tmp_path)
    with pytest.raises(P.PolicyError):
        evaluate("cancellation", claims(), registry=reg)


def test_shipped_policy_dir_has_expected_files() -> None:
    names = {p.name for p in policies_dir().glob("*.yaml")}
    assert {"claims_refunds.yaml", "cancellation.yaml", "order_change.yaml", "sanctions.yaml"} <= (
        names
    )
