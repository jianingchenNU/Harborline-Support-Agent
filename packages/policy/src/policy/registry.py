"""Policy registry: every *.yaml in a directory is a policy; the shipped one is loaded once."""

from __future__ import annotations

from collections.abc import Iterable
from functools import cache
from pathlib import Path

from policy.engine import Policy, PolicyVerdict, load_policy
from policy.errors import PolicyError
from policy.sanctions import SANCTIONS_FILE_NAME

POLICIES_DIR = Path(__file__).resolve().parent / "policies"
# Data files in a policy directory that are not policies (sanctions.yaml is read by the policies
# that call sanctioned(), see load_policy).
NON_POLICY_FILES = frozenset({SANCTIONS_FILE_NAME})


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
        """Load every *.yaml file in `path` except the data files (`NON_POLICY_FILES`, plus
        `exclude`), sorted, fail fast on the first invalid one. A policy that calls sanctioned()
        reads `path/sanctions.yaml`."""
        skip = NON_POLICY_FILES | frozenset(exclude)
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
    """The shipped policies (validated and self-tested on first use; call at startup). The
    order_change policy loads and versions the shipped sanctions.yaml."""
    return PolicyRegistry.from_dir(POLICIES_DIR, exclude=NON_POLICY_FILES)


def evaluate(
    policy_id: str, facts: object, *, registry: PolicyRegistry | None = None
) -> PolicyVerdict:
    """Evaluate `facts` with policy `policy_id` (default: the shipped registry)."""
    return (registry or default_registry()).evaluate(policy_id, facts)


__all__ = ["NON_POLICY_FILES", "POLICIES_DIR", "PolicyRegistry", "default_registry", "evaluate"]
