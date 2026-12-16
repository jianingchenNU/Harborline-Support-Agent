"""The shipped YAML files load, validate, and their inline tests pass (checked by the loader)."""

from __future__ import annotations

import pytest
import yaml
from policy_testkit import P, policies_dir

POLICIES = ["claims_refunds", "cancellation", "order_change"]


def test_default_registry_loads_everything() -> None:
    assert P.default_registry() is not None


@pytest.mark.parametrize("policy_id", POLICIES)
def test_each_shipped_policy_loads_with_versioned_id(policy_id: str) -> None:
    pol = P.load_policy(policies_dir() / f"{policy_id}.yaml")
    assert pol.policy_id == policy_id
    assert "+" in pol.policy_version


@pytest.mark.parametrize("policy_id", POLICIES)
def test_each_shipped_policy_has_inline_tests(policy_id: str) -> None:
    data = yaml.safe_load((policies_dir() / f"{policy_id}.yaml").read_text())
    assert len(data.get("tests", [])) >= (3 if policy_id == "claims_refunds" else 2)
    assert data["evaluation"] == "first_terminal_match"


def test_claims_refunds_keeps_the_example_rule_ids() -> None:
    data = yaml.safe_load((policies_dir() / "claims_refunds.yaml").read_text())
    ids = {r["id"] for r in data["rules"]}
    assert {
        "CLM-SENDER-VERIFIED",
        "CLM-WINDOW-DAMAGE-7D",
        "CLM-WINDOW-SHORTAGE-14D",
        "CLM-WINDOW-QUALITY-30D",
        "CLM-EVIDENCE-PHOTOS",
        "CLM-ELIGIBLE-AMOUNT",
        "REF-CUMULATIVE-CAP",
        "REF-CREDIT-HOLD",
        "CLM-AUTO-BAND-USD200",
        "REF-SUPERVISOR-BAND",
        "REF-TWO-KEY",
    } <= ids


def test_no_rule_text_is_evaluated_by_python() -> None:
    """Guard: the engine package must not call eval/exec/compile on rule text."""
    import re

    src = policies_dir().parent
    offenders = [
        str(p)
        for p in src.rglob("*.py")
        if re.search(r"(?<![\w.])(eval|exec|compile)\(|literal_eval", p.read_text())
    ]
    assert offenders == []
