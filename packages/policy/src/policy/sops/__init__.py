"""SOP data shipped with the policy package (plan §3: `policy/sops/*.yaml`)."""

from policy.sops.intent_map import IntentRoute, load_intent_map

__all__ = ["IntentRoute", "load_intent_map"]
