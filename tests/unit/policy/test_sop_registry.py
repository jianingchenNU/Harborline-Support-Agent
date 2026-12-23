# ruff: noqa: PT018
"""The SOP registry (M5.2; plan "M5.2", FR-SOP-01, changelog v1.1.15).

Interface fixed for the implementer, module `policy.sops.registry`:
- `REGISTRY_FILE` (`packages/policy/src/policy/sops/registry.yaml`), top level keys `version`
  and `sops`; `sops` maps an SOP id to its fields: `version`, `read_tools`, `actions`,
  `required_facts`, `prompt`, `policy_id`, `max_tool_calls`, `max_idle_turns`,
  `default_autonomy`, `gather_model`. Unknown keys are refused.
- `SopSpec`: frozen pydantic model with `sop_id` and those fields (tuples for the lists).
- `load_sop_registry(path=None, *, policy_ids=None) -> SopRegistry` (`policy_ids` defaults to
  `policy.default_registry().ids()`); any invalid file raises `policy.errors.PolicyError`.
  `SopRegistry`: `.version`, `.get(sop_id)`, `.ids()`, `.specs()` (sorted by id).
- `default_sop_registry()`: the shipped registry, cached.
- `READ_TOOLS` (the tools a model may be offered: the R0 tools of `agent.tools.mcp_caller`
  plus `kb_search`), `WRITE_TOOLS` (the eight write tools of contracts/mcp-tools.md) and
  `NO_POLICY = "none"`.

Owner ruling 1 (changelog v1.1.15): "policy_id: none for read-only SOPs is accepted" (a
registered policy id or the literal `none`).
Ruling 3: the `sop_gather` model role is a registry setting decided later by measurement, so
no test here says which one it is.
"""

from __future__ import annotations

import copy
import importlib
from pathlib import Path
from typing import Any

import pytest
import yaml
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from agent.classification import IntentId
from agent.llm.router import ROLES
from agent.prompt_files import load_prompt
from agent.tools.mcp_caller import READ_ONLY_TOOLS
from policy import default_registry
from policy.errors import PolicyError
from policy.sops.intent_map import load_intent_map

REGISTRY_VERSION = "2026.12.1"
AUTONOMY = {"L0", "L1", "L2", "L3"}
WRITE_TOOLS = {
    "send_document",
    "create_claim",
    "request_order_change",
    "cancel_order",
    "create_rma",
    "update_contact",
    "issue_credit_note",
    "issue_refund",
}
POLICYLESS = {"send_document", "create_rma", "update_contact"}
SOP_KEYS = {
    "version",
    "read_tools",
    "actions",
    "required_facts",
    "prompt",
    "policy_id",
    "max_tool_calls",
    "max_idle_turns",
    "default_autonomy",
    "gather_model",
}


def reg() -> Any:
    return importlib.import_module("policy.sops.registry")


def raw() -> dict[str, Any]:
    """The shipped registry file as plain data (to build invalid variants of it)."""
    data = yaml.safe_load(Path(reg().REGISTRY_FILE).read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def write(tmp_path: Path, data: dict[str, Any]) -> Path:
    path = tmp_path / "registry.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def sop(data: dict[str, Any], sop_id: str = "SOP-ORD-01") -> dict[str, Any]:
    sops: dict[str, Any] = data["sops"]
    entry: dict[str, Any] = sops[sop_id]
    return entry


# --- the shipped registry ---------------------------------------------------------------------
def test_the_registry_file_lives_next_to_the_intent_map() -> None:
    path = Path(reg().REGISTRY_FILE)
    assert path.name == "registry.yaml"
    assert path.parent.name == "sops"
    assert path.parent.parent.name == "policy"
    assert path.is_file()


def test_the_shipped_registry_loads_with_version_2026_12_1() -> None:
    registry = reg().default_sop_registry()
    assert registry.version == REGISTRY_VERSION
    assert reg().load_sop_registry().version == REGISTRY_VERSION


def test_every_intent_of_the_taxonomy_maps_to_exactly_one_registered_sop() -> None:
    routes = load_intent_map()
    assert set(routes) == {i.value for i in IntentId}  # the taxonomy, nothing more or less
    sop_ids = [route.sop_id for route in routes.values()]
    assert len(sop_ids) == len(set(sop_ids)) == len(IntentId)  # one SOP per intent
    assert set(sop_ids) <= reg().default_sop_registry().ids()  # M5.2 check named in plan 4.1


def test_every_registered_sop_is_reachable_from_an_intent() -> None:
    mapped = {route.sop_id for route in load_intent_map().values()}
    assert reg().default_sop_registry().ids() == mapped


def test_every_sop_declares_version_allowlist_required_facts_and_policy_id() -> None:
    entries = raw()["sops"]
    assert set(entries) == reg().default_sop_registry().ids()
    for sop_id, entry in entries.items():
        assert set(entry) == SOP_KEYS, sop_id  # nothing implicit, nothing extra
    for spec in reg().default_sop_registry().specs():
        assert isinstance(spec.version, str) and spec.version, spec.sop_id
        assert isinstance(spec.read_tools, tuple), spec.sop_id
        assert isinstance(spec.required_facts, tuple), spec.sop_id
        assert isinstance(spec.policy_id, str) and spec.policy_id, spec.sop_id


def test_the_order_status_sop_carries_the_registry_version() -> None:
    assert reg().default_sop_registry().get("SOP-ORD-01").version == REGISTRY_VERSION


def test_read_tools_are_read_only_tools_or_kb_search() -> None:
    allowed = set(READ_ONLY_TOOLS) | {"kb_search"}
    for spec in reg().default_sop_registry().specs():
        assert set(spec.read_tools) <= allowed, (spec.sop_id, set(spec.read_tools) - allowed)
        assert len(set(spec.read_tools)) == len(spec.read_tools), spec.sop_id


def test_actions_are_write_tools_and_never_read_tools() -> None:
    for spec in reg().default_sop_registry().specs():
        assert set(spec.actions) <= WRITE_TOOLS, (spec.sop_id, set(spec.actions) - WRITE_TOOLS)
        assert not set(spec.actions) & set(spec.read_tools), spec.sop_id


def test_the_loader_knows_exactly_the_tool_sets_of_the_contracts() -> None:
    # M6.1c: the loader's read vocabulary is what a model may be offered; the caller's
    # READ_ONLY_TOOLS also holds the code-only read(s) (get_auto_approved_total)
    code_only = set(importlib.import_module("agent.tools.mcp_caller").CODE_ONLY_READ_TOOLS)
    assert set(reg().READ_TOOLS) == (set(READ_ONLY_TOOLS) - code_only) | {"kb_search"}
    assert not set(reg().READ_TOOLS) & code_only
    assert set(reg().WRITE_TOOLS) == WRITE_TOOLS
    assert not set(reg().READ_TOOLS) & set(reg().WRITE_TOOLS)
    assert reg().NO_POLICY == "none"


def test_the_policy_id_is_a_registered_policy_or_none() -> None:
    known = default_registry().ids()
    for spec in reg().default_sop_registry().specs():
        assert spec.policy_id == "none" or spec.policy_id in known, spec.sop_id


def test_an_sop_that_proposes_a_policy_action_names_a_policy() -> None:
    # The risk gate blocks any write of an SOP with `none` (changelog v1.1.15), except the three
    # actions the engine has no policy for: owner ruling 2026-12-19 "the three policy-less
    # actions use commerce-mcp's default rule" (supervisor approval, never auto).
    for spec in reg().default_sop_registry().specs():
        if set(spec.actions) - POLICYLESS:
            assert spec.policy_id != "none", spec.sop_id


def test_the_read_only_sops_of_the_ruling_declare_policy_none() -> None:
    expected = {
        "SOP-ORD-01",
        "SOP-PAY-01",
        "SOP-KB-01",
        "SOP-KB-02",
        "SOP-SAL-02",
        "SOP-GEN-01",
        "SOP-NOI-01",
    }
    registry = reg().default_sop_registry()
    for sop_id in expected:
        spec = registry.get(sop_id)
        assert spec.policy_id == "none", sop_id
        assert spec.actions == (), sop_id


def test_budgets_are_eight_tool_calls_and_three_idle_turns() -> None:
    for spec in reg().default_sop_registry().specs():
        assert (spec.max_tool_calls, spec.max_idle_turns) == (8, 3), spec.sop_id


def test_default_autonomy_and_gather_model_role_are_valid_settings() -> None:
    for spec in reg().default_sop_registry().specs():
        assert spec.default_autonomy in AUTONOMY, spec.sop_id
        assert spec.gather_model in ROLES, spec.sop_id  # which role is not pinned (ruling 3)


def test_default_autonomy_is_the_value_of_the_spec_5_table() -> None:
    # spec §5 table "Default autonomy" (the intent's level): L1 read-only answers, L0 for writes
    # and never-auto intents; SOP-DOC-01 L2 and SOP-NOI-01 L2.
    expected = {
        "SOP-ORD-01": "L1",
        "SOP-DOC-01": "L2",
        "SOP-PAY-01": "L1",
        "SOP-SEC-01": "L0",
        "SOP-ORD-02": "L0",
        "SOP-ORD-03": "L0",
        "SOP-ORD-04": "L1",
        "SOP-CLM-01": "L0",
        "SOP-CLM-02": "L0",
        "SOP-CLM-03": "L0",
        "SOP-REF-01": "L0",
        "SOP-REF-02": "L0",
        "SOP-KB-01": "L1",
        "SOP-KB-02": "L1",
        "SOP-SAL-01": "L0",
        "SOP-SAL-02": "L1",
        "SOP-ACC-01": "L0",
        "SOP-ESC-01": "L0",
        "SOP-NOI-01": "L2",
        "SOP-GEN-01": "L0",
    }
    registry = reg().default_sop_registry()
    assert {s.sop_id: s.default_autonomy for s in registry.specs()} == expected


def test_every_sop_has_a_loadable_versioned_prompt() -> None:
    for spec in reg().default_sop_registry().specs():
        prompt = load_prompt(spec.prompt)  # packages/agent/src/agent/prompts/<name>.md
        assert prompt.version and prompt.text, spec.sop_id


def test_the_gather_sops_the_scenarios_use_have_the_tools_they_need() -> None:
    registry = reg().default_sop_registry()
    assert {"get_order", "get_shipment_tracking", "list_orders"} <= set(
        registry.get("SOP-ORD-01").read_tools
    )
    assert "list_documents" in registry.get("SOP-DOC-01").read_tools
    for spec in registry.specs():
        assert "issue_refund" not in spec.read_tools


# --- the loader refuses invalid files ---------------------------------------------------------
def test_the_shipped_file_round_trips_through_the_loader(tmp_path: Path) -> None:
    assert (
        reg().load_sop_registry(write(tmp_path, raw())).ids() == reg().default_sop_registry().ids()
    )


def _mutations() -> list[tuple[str, Any]]:
    def read_tool_that_writes(d: dict[str, Any]) -> None:
        sop(d)["read_tools"] = [*sop(d)["read_tools"], "issue_refund"]

    def unknown_read_tool(d: dict[str, Any]) -> None:
        sop(d)["read_tools"] = [*sop(d)["read_tools"], "get_everything"]

    def action_that_reads(d: dict[str, Any]) -> None:
        sop(d)["actions"] = ["get_order"]

    def action_overlapping(d: dict[str, Any]) -> None:
        sop(d, "SOP-DOC-01")["actions"] = ["send_document"]
        sop(d, "SOP-DOC-01")["read_tools"] = [*sop(d, "SOP-DOC-01")["read_tools"], "send_document"]

    def unknown_policy(d: dict[str, Any]) -> None:
        sop(d)["policy_id"] = "no_such_policy"

    def missing_policy_id(d: dict[str, Any]) -> None:
        del sop(d)["policy_id"]

    def missing_version(d: dict[str, Any]) -> None:
        del sop(d)["version"]

    def unknown_key(d: dict[str, Any]) -> None:
        sop(d)["autonomous"] = True

    def bad_autonomy(d: dict[str, Any]) -> None:
        sop(d)["default_autonomy"] = "L4"

    def zero_budget(d: dict[str, Any]) -> None:
        sop(d)["max_tool_calls"] = 0

    def no_registry_version(d: dict[str, Any]) -> None:
        del d["version"]

    def unknown_top_key(d: dict[str, Any]) -> None:
        d["extra"] = 1

    def bad_role(d: dict[str, Any]) -> None:
        sop(d)["gather_model"] = "gpt-5"

    cases = {
        "a write tool in read_tools": read_tool_that_writes,
        "an unknown tool in read_tools": unknown_read_tool,
        "a read tool in actions": action_that_reads,
        "a tool in both lists": action_overlapping,
        "an unknown policy id": unknown_policy,
        "no policy id": missing_policy_id,
        "no version": missing_version,
        "an unknown key": unknown_key,
        "autonomy L4": bad_autonomy,
        "a zero tool budget": zero_budget,
        "no registry version": no_registry_version,
        "an unknown top-level key": unknown_top_key,
        "an unknown model role": bad_role,
    }
    return list(cases.items())


@pytest.mark.parametrize(("name", "mutate"), _mutations(), ids=[name for name, _ in _mutations()])
def test_the_loader_refuses(name: str, mutate: Any, tmp_path: Path) -> None:
    data = copy.deepcopy(raw())
    mutate(data)
    with pytest.raises(PolicyError):
        reg().load_sop_registry(write(tmp_path, data))


def test_a_policy_id_must_be_one_of_the_given_policy_ids(tmp_path: Path) -> None:
    # A small file of its own, so the check does not depend on which policies the shipped
    # registry names (it names the real ones, see the next tests).
    entry = copy.deepcopy(sop(raw(), "SOP-ORD-03"))
    entry["policy_id"] = "cancellation"
    small = {"version": REGISTRY_VERSION, "sops": {"SOP-ORD-03": entry}}
    ok = reg().load_sop_registry(write(tmp_path, small), policy_ids=frozenset({"cancellation"}))
    assert ok.get("SOP-ORD-03").policy_id == "cancellation"
    with pytest.raises(PolicyError):
        reg().load_sop_registry(write(tmp_path, small), policy_ids=frozenset({"other"}))
    entry["policy_id"] = "no_such_policy"
    with pytest.raises(PolicyError):
        reg().load_sop_registry(write(tmp_path, small), policy_ids=frozenset({"cancellation"}))


def test_the_shipped_file_names_real_policy_ids_only() -> None:
    real = default_registry().ids()
    assert {"cancellation", "order_change", "claims_refunds"} <= real
    assert reg().load_sop_registry(policy_ids=real).ids() == reg().default_sop_registry().ids()
    named = {s.policy_id for s in reg().default_sop_registry().specs()} - {"none"}
    assert named and named <= real
    with pytest.raises(PolicyError):  # the shipped file really uses policies, not only `none`
        reg().load_sop_registry(policy_ids=frozenset())


# --- M5.2 part 2b: the SOPs declare their write actions ---------------------------------------
# sop id -> (actions, policy id). spec §5 "Max risk": R1 send a document, R2 modify/cancel an
# order, RMA, contact change, R3 money. The policy of an action is the engine's: order_change,
# cancellation (claims_refunds comes with M5.2b's facts). send_document, create_rma and
# update_contact have no policy in the engine.
DECLARED: dict[str, tuple[set[str], str]] = {
    "SOP-ORD-02": ({"request_order_change"}, "order_change"),
    "SOP-ORD-03": ({"cancel_order"}, "cancellation"),
    "SOP-DOC-01": ({"send_document"}, "none"),
    "SOP-REF-02": ({"create_rma"}, "none"),
    "SOP-ACC-01": ({"update_contact"}, "none"),
}
CLAIM_ACTIONS = {"create_claim", "issue_credit_note", "issue_refund"}
CLAIM_SOPS = {"SOP-CLM-01", "SOP-CLM-02", "SOP-CLM-03", "SOP-REF-01"}


@pytest.mark.parametrize("sop_id", sorted(DECLARED))
def test_a_write_sop_declares_its_actions_and_policy(sop_id: str) -> None:
    spec = reg().default_sop_registry().get(sop_id)
    actions, policy = DECLARED[sop_id]
    assert set(spec.actions) == actions
    assert spec.policy_id == policy
    assert not set(spec.actions) & set(spec.read_tools)  # an action is never offered to a model


def test_the_other_sops_propose_nothing_or_only_claims_actions_with_the_claims_policy() -> None:
    for spec in reg().default_sop_registry().specs():
        if spec.sop_id in DECLARED:
            continue
        if spec.sop_id in CLAIM_SOPS:
            # M5.2b derives the claims facts; until then these may declare nothing
            assert set(spec.actions) <= CLAIM_ACTIONS, spec.sop_id
            assert spec.policy_id == ("claims_refunds" if spec.actions else "none"), spec.sop_id
        else:
            assert spec.actions == () and spec.policy_id == "none", spec.sop_id


def test_the_policyless_actions_are_the_three_of_the_owner_ruling() -> None:
    assert set(reg().POLICYLESS_ACTIONS) == POLICYLESS
    assert set(reg().POLICYLESS_ACTIONS) <= set(reg().WRITE_TOOLS)


def test_the_cancellation_and_order_change_sops_can_gather_what_their_policies_need() -> None:
    registry = reg().default_sop_registry()
    for sop_id in ("SOP-ORD-02", "SOP-ORD-03"):
        spec = registry.get(sop_id)
        # order status and lines, the buyer's account flags, the FX rate to USD: typed tool
        # results (changelog v1.1.15: ERP facts only from typed tool results)
        assert {"get_order", "get_buyer_profile", "get_fx_rate"} <= set(spec.read_tools), sop_id
        assert {"order", "buyer_profile"} <= set(spec.required_facts), sop_id
    assert "change_lines" in registry.get("SOP-ORD-02").required_facts  # what the buyer wants
    assert "document_type" in registry.get("SOP-DOC-01").required_facts
    assert {"change_lines", "document_type"} <= set(reg().BUYER_FACTS)  # never an ERP fact
    assert not {"change_lines", "document_type"} & set(reg().TOOL_FACTS.values())


@pytest.mark.parametrize(
    "actions",
    [
        ["cancel_order"],
        ["request_order_change"],
        ["issue_refund"],
        ["send_document", "cancel_order"],
    ],
)
def test_an_action_the_engine_has_a_policy_for_cannot_be_declared_with_policy_none(
    actions: list[str], tmp_path: Path
) -> None:
    data = copy.deepcopy(raw())
    sop(data, "SOP-ORD-03")["actions"] = actions
    sop(data, "SOP-ORD-03")["policy_id"] = "none"
    with pytest.raises(PolicyError):
        reg().load_sop_registry(write(tmp_path, data))


@pytest.mark.parametrize(
    "actions",
    [["send_document"], ["create_rma"], ["update_contact"], ["create_rma", "update_contact"]],
)
def test_policyless_actions_may_be_declared_with_policy_none(
    actions: list[str], tmp_path: Path
) -> None:
    data = copy.deepcopy(raw())
    sop(data, "SOP-ORD-03")["actions"] = actions
    sop(data, "SOP-ORD-03")["policy_id"] = "none"
    assert reg().load_sop_registry(write(tmp_path, data)).get("SOP-ORD-03").policy_id == "none"


def test_the_loader_refuses_a_missing_file_and_garbage(tmp_path: Path) -> None:
    with pytest.raises(PolicyError):
        reg().load_sop_registry(tmp_path / "nope.yaml")
    bad = tmp_path / "bad.yaml"
    bad.write_text("- just\n- a list\n", encoding="utf-8")
    with pytest.raises(PolicyError):
        reg().load_sop_registry(bad)


# --- property: a spec is valid exactly when its tool lists respect the contracts ------------
# M6.1c: the loader's read vocabulary excludes the code-only read(s)
_CODE_ONLY = set(importlib.import_module("agent.tools.mcp_caller").CODE_ONLY_READ_TOOLS)
READ = sorted((set(READ_ONLY_TOOLS) - _CODE_ONLY) | {"kb_search"})
WRITE = sorted(WRITE_TOOLS)


# deadline=None: each example writes and loads a file; a cold first call took 257 ms against the
# 200 ms default of Hypothesis (DeadlineExceeded, then 15 ms on the replay): a timing flake
@settings(
    max_examples=60,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(
    reads=st.lists(st.sampled_from(READ), unique=True, max_size=len(READ)),
    actions=st.lists(st.sampled_from(WRITE), unique=True, max_size=4),
)
def test_any_split_of_read_tools_and_write_actions_is_accepted(
    reads: list[str], actions: list[str], tmp_path_factory: pytest.TempPathFactory
) -> None:
    data = copy.deepcopy(raw())
    entry = sop(data, "SOP-DOC-01")
    entry["read_tools"], entry["actions"] = reads, actions
    entry["policy_id"] = "none" if not actions else default_registry_any()
    path = write(tmp_path_factory.mktemp("reg"), data)
    spec = reg().load_sop_registry(path).get("SOP-DOC-01")
    assert set(spec.read_tools) == set(reads)
    assert set(spec.actions) == set(actions)


# deadline=None: each example writes and loads a file; a cold first call took 257 ms against the
# 200 ms default of Hypothesis (DeadlineExceeded, then 15 ms on the replay): a timing flake
@settings(
    max_examples=60,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(
    write_tool=st.sampled_from(WRITE),
    reads=st.lists(st.sampled_from(READ), unique=True, max_size=4),
    position=st.integers(min_value=0, max_value=4),
)
def test_a_write_tool_among_the_read_tools_is_always_refused(
    write_tool: str, reads: list[str], position: int, tmp_path_factory: pytest.TempPathFactory
) -> None:
    data = copy.deepcopy(raw())
    tools = list(reads)
    tools.insert(min(position, len(tools)), write_tool)
    sop(data, "SOP-DOC-01")["read_tools"] = tools
    with pytest.raises(PolicyError):
        reg().load_sop_registry(write(tmp_path_factory.mktemp("reg"), data))


def default_registry_any() -> str:
    """Some registered policy id (an SOP with actions must not say `none`)."""
    return sorted(default_registry().ids())[0]
