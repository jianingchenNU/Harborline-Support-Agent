"""Policy engine (plan.md §5, constitution II): versioned YAML rules → PolicyVerdict.

Rule text is parsed and type-checked by `policy.expr` (own parser, no Python evaluation);
policies are validated and self-tested (inline `tests:`) at load time."""

from policy.engine import Policy, PolicyVerdict, load_policy
from policy.errors import PolicyError
from policy.registry import PolicyRegistry, default_registry, evaluate

__all__ = [
    "Policy",
    "PolicyError",
    "PolicyRegistry",
    "PolicyVerdict",
    "default_registry",
    "evaluate",
    "load_policy",
]
