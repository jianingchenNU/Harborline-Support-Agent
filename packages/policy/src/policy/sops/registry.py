"""The SOP registry (FR-SOP-01, plan §4.3; M5.2): `registry.yaml` next to the intent map.

Each SOP declares, explicitly and nothing else: its `version`, the read tools a model may be
offered (`read_tools`), the write tools it may propose (`actions`, never offered to a model),
the facts it needs (`required_facts`), its prompt, its `policy_id` (a registered policy or the
literal `none`; owner ruling 1 of changelog v1.1.15: "policy_id: none for read-only SOPs is
accepted", and an SOP with an action the engine has a policy for must name a policy because the
risk gate blocks such a write without a verdict; the three `POLICYLESS_ACTIONS` may be declared
with `none`: owner ruling 2026-12-19 "the three policy-less actions use commerce-mcp's default
rule", a supervisor's approval, never auto), its step budget (`max_tool_calls`,
`max_idle_turns`), its default autonomy (spec §5) and the model role of its gather loop
(`gather_model`; owner ruling 3: a registry setting, decided by the dev measurement of the SOP
eval).

The loader is strict: unknown keys, a write tool among the read tools, a read tool among the
actions, an unknown tool, an unknown policy id, a budget below 1, an unknown autonomy level or
model role, a missing file or a document that is not a mapping are all a `PolicyError`.

This package does not import the agent: the tool lists below are kept equal to
`agent.tools.mcp_caller.READ_ONLY_TOOLS` (plus `kb_search`) and to the write tools of
contracts/mcp-tools.md by tests.
"""

from __future__ import annotations

from collections.abc import Iterable
from functools import cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, ValidationError

from policy._yaml import as_mapping, as_str, read_yaml, reject_unknown_keys
from policy.errors import PolicyError

REGISTRY_FILE = Path(__file__).resolve().parent / "registry.yaml"
NO_POLICY = "none"

# Facts a read tool yields: the typed result of the tool is the fact (ERP facts only from typed
# tool results, changelog v1.1.15). The keys are every tool a model may be offered.
TOOL_FACTS: dict[str, str] = {
    "get_buyer_profile": "buyer_profile",
    "list_orders": "orders",
    "get_order": "order",
    "get_shipment_tracking": "shipment",
    "get_invoice": "invoices",
    "list_documents": "documents",
    "get_product": "product",
    "search_products": "products",
    "get_claims": "claims",
    "get_refund_history": "refunds",
    "get_fx_rate": "fx_rate",
    "kb_search": "kb_results",
}
# Tier R0 tools of contracts/mcp-tools.md a model may be offered (without the worker's own
# `find_contact_by_email`), plus the internal `kb_search`.
READ_TOOLS: frozenset[str] = frozenset(TOOL_FACTS)
# The write tools of contracts/mcp-tools.md ("Write tools"; `ProposedAction.action_type`).
WRITE_TOOLS: frozenset[str] = frozenset(
    {
        "send_document",
        "create_claim",
        "request_order_change",
        "cancel_order",
        "create_rma",
        "update_contact",
        "issue_credit_note",
        "issue_refund",
    }
)
# The write tools the engine has no policy for (owner ruling 2026-12-19, changelog v1.1.16:
# "the three policy-less actions use commerce-mcp's default rule"; `agent.risk` sends them to a
# supervisor, never auto). Every other write tool needs an SOP that names its policy.
POLICYLESS_ACTIONS: frozenset[str] = frozenset({"send_document", "create_rma", "update_contact"})
# Facts only the buyer can state (read from the email by `sop_extract`, never an ERP fact).
# `change_kind` (M5.2): what the buyer wants changed on an order (`qty`, `ship_to`, `date`,
# `other`); `ship_to` is handed to a human (`unsupported_change`). `change_lines` (M5.2 part
# 2b): the quantities the buyer wants, a list of {"sku", "new_qty"} (the one structured buyer
# fact; valued at the ERP's unit prices, never at a price the buyer states). `document_type`:
# the trade document the buyer asks for (PI, CI, PL, BL_COPY, COO, TEST_REPORT). M5.2b (claims):
# `claim_lines` the affected lines, a list of {"sku", "qty_affected"} (valued at the ERP's unit
# prices, never at a price or amount the buyer states); `claim_type` (damage | shortage |
# wrong_item | quality) where the SOP does not fix it; `requested_resolution` what the buyer
# asks for (a refund, a credit note, or unspecified: a credit note).
BUYER_FACTS: frozenset[str] = frozenset(
    {
        "requested_change",
        "change_kind",
        "change_lines",
        "document_type",
        "claim_description",
        "claim_lines",
        "claim_type",
        "requested_resolution",
        "refund_reason",
    }
)
KNOWN_FACTS: frozenset[str] = frozenset(TOOL_FACTS.values()) | BUYER_FACTS
MODEL_ROLES: tuple[str, ...] = ("fast", "reasoning")  # = agent.llm.router.ROLES

Autonomy = Literal["L0", "L1", "L2", "L3"]
ModelRole = Literal["fast", "reasoning"]
_TOP_KEYS = frozenset({"version", "sops"})


class SopSpec(BaseModel):
    """One SOP of the registry (frozen; the lists are tuples)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    sop_id: StrictStr = Field(min_length=1)
    version: StrictStr = Field(min_length=1)
    read_tools: tuple[StrictStr, ...]
    actions: tuple[StrictStr, ...]
    required_facts: tuple[StrictStr, ...]
    prompt: StrictStr = Field(min_length=1)
    policy_id: StrictStr = Field(min_length=1)
    max_tool_calls: StrictInt = Field(ge=1)
    max_idle_turns: StrictInt = Field(ge=1)
    default_autonomy: Autonomy
    gather_model: ModelRole


class SopRegistry:
    def __init__(self, version: str, specs: Iterable[SopSpec]) -> None:
        self.version = version
        self._specs = {spec.sop_id: spec for spec in specs}

    def get(self, sop_id: str) -> SopSpec:
        try:
            return self._specs[sop_id]
        except KeyError:
            raise PolicyError(f"unknown SOP {sop_id!r}") from None

    def ids(self) -> frozenset[str]:
        return frozenset(self._specs)

    def specs(self) -> tuple[SopSpec, ...]:
        return tuple(self._specs[k] for k in sorted(self._specs))


_SOP_KEYS = frozenset(SopSpec.model_fields) - {"sop_id"}  # the id is the entry's key


def _unique(values: tuple[str, ...], where: str) -> None:
    if len(set(values)) != len(values):
        raise PolicyError(f"{where}: duplicate entries")


def _check(spec: SopSpec, policy_ids: frozenset[str], where: str) -> None:
    for name, values in (
        ("read_tools", spec.read_tools),
        ("actions", spec.actions),
        ("required_facts", spec.required_facts),
    ):
        _unique(values, f"{where}: {name}")
    not_read = sorted(set(spec.read_tools) - READ_TOOLS)
    if not_read:
        raise PolicyError(f"{where}: read_tools holds non-read tool(s) {', '.join(not_read)}")
    not_write = sorted(set(spec.actions) - WRITE_TOOLS)
    if not_write:
        raise PolicyError(f"{where}: actions holds non-write tool(s) {', '.join(not_write)}")
    unknown_facts = sorted(set(spec.required_facts) - KNOWN_FACTS)
    if unknown_facts:
        raise PolicyError(f"{where}: unknown required fact(s) {', '.join(unknown_facts)}")
    if spec.policy_id != NO_POLICY and spec.policy_id not in policy_ids:
        raise PolicyError(f"{where}: unknown policy_id {spec.policy_id!r}")
    with_policy = sorted(set(spec.actions) - POLICYLESS_ACTIONS)
    if with_policy and spec.policy_id == NO_POLICY:
        raise PolicyError(
            f"{where}: action(s) {', '.join(with_policy)} need a policy, not {NO_POLICY!r}"
        )


def load_sop_registry(
    path: Path | None = None, *, policy_ids: frozenset[str] | None = None
) -> SopRegistry:
    """Parse and validate a registry file (default: the shipped one). `policy_ids` are the
    policy ids an SOP may name (default: the shipped policy registry)."""
    path = REGISTRY_FILE if path is None else path
    name = path.name
    if policy_ids is None:
        from policy.registry import default_registry

        policy_ids = default_registry().ids()
    try:
        data, _ = read_yaml(path)
    except OSError as exc:
        raise PolicyError(f"{name}: cannot read the SOP registry: {exc}") from None
    top = as_mapping(data, name)
    reject_unknown_keys(top, _TOP_KEYS, name)
    if "version" not in top:
        raise PolicyError(f"{name}: no registry version")
    version = as_str(top["version"], f"{name}: version")
    if not version:
        raise PolicyError(f"{name}: empty registry version")
    specs: list[SopSpec] = []
    for sop_id, node in as_mapping(top.get("sops"), f"{name}: sops").items():
        where = f"{name}: {sop_id}"
        fields = as_mapping(node, where)
        reject_unknown_keys(fields, _SOP_KEYS, where)
        try:
            spec = SopSpec.model_validate({**fields, "sop_id": sop_id})
        except ValidationError as exc:
            raise PolicyError(f"{where}: {exc}") from None
        _check(spec, policy_ids, where)
        specs.append(spec)
    if not specs:
        raise PolicyError(f"{name}: no SOPs")
    return SopRegistry(version, specs)


@cache
def default_sop_registry() -> SopRegistry:
    """The shipped registry, loaded and validated once."""
    return load_sop_registry()


__all__ = [
    "BUYER_FACTS",
    "KNOWN_FACTS",
    "MODEL_ROLES",
    "NO_POLICY",
    "POLICYLESS_ACTIONS",
    "READ_TOOLS",
    "REGISTRY_FILE",
    "TOOL_FACTS",
    "WRITE_TOOLS",
    "SopRegistry",
    "SopSpec",
    "default_sop_registry",
    "load_sop_registry",
]
