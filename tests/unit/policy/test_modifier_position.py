"""Q3: approvers = union(band, EVERY matching approver_modifier), wherever the modifier sits in
the file. A flag modifier placed after the band rule must still add its approvers."""

from __future__ import annotations

from pathlib import Path

from policy_testkit import P, cancellation, eur, write_policy

BAND = (
    "  - id: R-BAND\n"
    "    when: \"order_status == 'IN_PRODUCTION'\"\n"
    "    then: { decision: needs_approval, approvers: [supervisor] }\n"
)
AUTO_BAND = (
    "  - id: R-AUTO\n"
    "    when: \"order_status == 'PENDING_DEPOSIT'\"\n"
    "    then: { decision: auto_approve, approvers: [] }\n"
)
HOLD = (
    "  - id: R-HOLD\n"
    "    kind: approver_modifier\n"
    "    when: \"'credit_hold' in buyer_flags\"\n"
    "    then: { add_approvers: [finance], blocks_auto_approve: true }\n"
)


def _registry(tmp_path: Path, rules: str) -> object:
    tmp_path.mkdir(parents=True, exist_ok=True)
    write_policy(tmp_path / "cancellation.yaml", rules)
    return P.PolicyRegistry.from_dir(tmp_path)


def test_modifier_after_the_band_still_adds_its_approvers(tmp_path: Path) -> None:
    reg = _registry(tmp_path, BAND + HOLD)
    facts = cancellation(
        order_status="IN_PRODUCTION", buyer_flags=["credit_hold"], affected_lines_value=eur("10.00")
    )
    verdict = P.evaluate("cancellation", facts, registry=reg)
    assert verdict.decision == "needs_approval"
    assert verdict.approvers == frozenset({"finance", "supervisor"})
    assert "R-HOLD" in verdict.rule_ids


def test_modifier_after_an_auto_band_still_blocks_auto(tmp_path: Path) -> None:
    reg = _registry(tmp_path, AUTO_BAND + HOLD)
    facts = cancellation(
        order_status="PENDING_DEPOSIT",
        buyer_flags=["credit_hold"],
        affected_lines_value=eur("10.00"),
    )
    verdict = P.evaluate("cancellation", facts, registry=reg)
    assert verdict.decision == "needs_approval"
    assert verdict.approvers == frozenset({"finance"})


def test_position_does_not_change_the_verdict(tmp_path: Path) -> None:
    facts = cancellation(
        order_status="IN_PRODUCTION", buyer_flags=["credit_hold"], affected_lines_value=eur("10.00")
    )
    before = P.evaluate("cancellation", facts, registry=_registry(tmp_path / "a", HOLD + BAND))
    after = P.evaluate("cancellation", facts, registry=_registry(tmp_path / "b", BAND + HOLD))
    assert before.decision == after.decision
    assert before.approvers == after.approvers
