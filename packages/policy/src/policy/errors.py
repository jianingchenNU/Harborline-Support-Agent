"""Errors raised by the policy engine."""

from __future__ import annotations


class PolicyError(Exception):
    """Invalid policy file, failed inline test, unknown policy, wrong facts, or an evaluation
    error. Messages name the policy and the offending rule or test so that a bad file fails
    fast at load time (plan.md §5)."""


__all__ = ["PolicyError"]
