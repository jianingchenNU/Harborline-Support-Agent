"""Policy registry: every *.yaml in a directory is a policy; the shipped one is loaded once."""

from __future__ import annotations

from collections.abc import Iterable
from functools import cache
from pathlib import Path

from policy.engine import Policy, PolicyVerdict, load_policy
from policy.errors import PolicyError

POLICIES_DIR = Path(__file__).resolve().parent / "policies"
# Data files in the shipped directory that are not policies.
NON_POLICY_FILES = frozenset({"sanctions.yaml"})


class PolicyRegistry:
    def __init__(self, policies: Iterable[Policy]) -> None:
        self._policies: dict[str, Policy] = {}
        for policy in policies:
            if policy.policy_id in self._policies:
                other = self._policies[policy.policy_id].source.name
                raise PolicyError(
                    f"duplicate policy_id {policy.policy_id!r} in {policy.source.name} and {other}"
                )
            self._policies[policy.policy_id] = policy

    @classmethod
    def from_dir(cls, path: Path | str, *, exclude: Iterable[str] = ()) -> PolicyRegistry:
        """Load every *.yaml file in `path` (sorted, fail fast on the first invalid one)."""
        skip = frozenset(exclude)
        files = sorted(p for p in Path(path).glob("*.yaml") if p.name not in skip)
        return cls(load_policy(p) for p in files)

    def get(self, policy_id: str) -> Policy:
        try:
            return self._policies[policy_id]
        except KeyError:
            raise PolicyError(f"unknown policy {policy_id!r}") from None

    def ids(self) -> frozenset[str]:
        return frozenset(self._policies)

    def evaluate(self, policy_id: str, facts: object) -> PolicyVerdict:
        return self.get(policy_id).evaluate(facts)


@cache
def default_registry() -> PolicyRegistry:
    """The shipped policies (validated and self-tested on first use; call at startup)."""
    from policy.sanctions import sanctioned_destinations

    sanctioned_destinations()  # fail fast on a broken sanctions list too
    return PolicyRegistry.from_dir(POLICIES_DIR, exclude=NON_POLICY_FILES)


def evaluate(
    policy_id: str, facts: object, *, registry: PolicyRegistry | None = None
) -> PolicyVerdict:
    """Evaluate `facts` with policy `policy_id` (default: the shipped registry)."""
    return (registry or default_registry()).evaluate(policy_id, facts)


__all__ = ["POLICIES_DIR", "PolicyRegistry", "default_registry", "evaluate"]
