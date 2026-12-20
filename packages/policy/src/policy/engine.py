"""Policy files → validated `Policy` objects → `PolicyVerdict`.

Semantics (plan.md §5, spec FR-HITL-04 / Q3, changelog v1.1.3):

* `evaluation: first_terminal_match` is the only mode. Evaluation has two passes:
  1. every compute and `approver_modifier` rule runs in file order, wherever it sits relative
     to the terminal rules (Q3: approvers come from EVERY matching modifier). A compute's
     optional `when` may only re-assign a name that an earlier, unconditional compute
     defined, so every name is always defined. Each expression is type-checked against the
     facts and the compute names defined ABOVE it in the file, so a modifier that uses a
     compute name defined later is rejected at load.
  2. terminal rules run in file order; the first match decides.
* rule_ids order (deterministic): the fired rules (matched computes and modifiers, plus the
  deciding terminal rule when it is recorded) sorted by their position in the file.
* For a band decision (auto_approve / needs_approval) approvers = band approvers + modifier
  approvers; a non-empty set means needs_approval. If the first matching band is an
  auto_approve band and a matching modifier blocks auto-approval (or adds approvers),
  evaluation stops there: needs_approval with the modifier approvers only; the auto band is
  not recorded in rule_ids.
* reject / needs_info carry no approvers; flags never rescue them. escalate carries only the
  approvers its own rule names.
* No terminal match → escalate (fail closed).
* `kind: resolution` rules (claims_refunds 2026.12.4, M5.2b) are non-terminal: `then` holds only
  a `resolution`. After a band decision (auto_approve / needs_approval, also an auto band
  stopped by a modifier) the first matching resolution rule in file order sets the verdict's
  resolution (over the band's own) and is recorded in rule_ids; after reject / needs_info /
  escalate it is neither applied nor recorded (such a verdict states no resolution of its own
  from it). Its `when` is type-checked like a modifier's (compute names defined above it).
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Literal, cast

from pydantic import BaseModel, ConfigDict, ValidationError

from common.money import Money
from policy import expr as ex
from policy._yaml import (
    as_bool,
    as_list,
    as_mapping,
    as_str,
    as_str_list,
    read_yaml,
    reject_unknown_keys,
)
from policy.errors import PolicyError
from policy.facts import FACTS_BY_POLICY, PolicyFacts
from policy.sanctions import SANCTIONS_FILE_NAME, load_sanctions

Decision = Literal["auto_approve", "needs_approval", "reject", "needs_info", "escalate"]
DECISIONS: frozenset[str] = frozenset(
    {"auto_approve", "needs_approval", "reject", "needs_info", "escalate"}
)
BAND_DECISIONS: frozenset[str] = frozenset({"auto_approve", "needs_approval"})
APPROVERS: frozenset[str] = frozenset({"supervisor", "finance"})
# needs_approval must always name a human; a band that names none falls back to this one.
DEFAULT_APPROVER = "supervisor"
EVALUATION_MODE = "first_terminal_match"

ComputedValue = Money | Decimal | int | bool | str | date


class PolicyVerdict(BaseModel):
    """The engine's authoritative answer (constitution II). Frozen and comparable."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    policy_id: str
    policy_version: str
    decision: Decision
    approvers: frozenset[str]
    approval_level: str | None  # canonical sorted "+"-join of approvers, None when empty
    rule_ids: tuple[str, ...]  # firing order: compute, modifiers, the terminal rule
    computed: dict[str, ComputedValue]
    reasons: tuple[str, ...] = ()
    resolution: str | None = None
    ask_for: tuple[str, ...] = ()


# --- rules ------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class ComputeRule:
    id: str
    when: ex.Expr | None
    assignments: tuple[tuple[str, ex.Expr], ...]


@dataclass(frozen=True, slots=True)
class ModifierRule:
    id: str
    when: ex.Expr
    add_approvers: frozenset[str]
    blocks_auto_approve: bool


@dataclass(frozen=True, slots=True)
class TerminalRule:
    id: str
    when: ex.Expr
    decision: Decision
    approvers: frozenset[str]
    reason: str | None
    resolution: str | None
    ask_for: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ResolutionRule:
    id: str
    when: ex.Expr
    resolution: str


Rule = ComputeRule | ModifierRule | ResolutionRule | TerminalRule


@dataclass(frozen=True, slots=True)
class Policy:
    policy_id: str
    version: str
    # f"{version}+{sha256(file bytes [+ sanctions.yaml bytes])[:12]}": the sanctions list is
    # folded in only for a policy whose rules call sanctioned()
    policy_version: str
    facts_model: type[PolicyFacts]
    rules: tuple[Rule, ...]
    source: Path
    # the case-folded list sanctioned() screens against (None: the policy does not screen)
    sanctions: frozenset[str] | None = None
    rule_index: Mapping[str, int] = field(default_factory=dict[str, int])  # id -> file position

    def __post_init__(self) -> None:
        object.__setattr__(self, "rule_index", {r.id: i for i, r in enumerate(self.rules)})

    def evaluate(self, facts: object) -> PolicyVerdict:
        if type(facts) is not self.facts_model:
            raise PolicyError(
                f"{self.policy_id}: facts must be {self.facts_model.__name__}, "
                f"got {type(facts).__name__}"
            )
        return _evaluate(self, facts)


def _facts_env(policy: Policy, facts: PolicyFacts) -> dict[str, ex.Value]:
    env: dict[str, ex.Value] = {}
    for name in type(facts).model_fields:
        value: object = getattr(facts, name)
        if isinstance(value, list):
            env[name] = tuple(cast(list[str], value))
        else:
            env[name] = cast(ex.Value, value)
    if policy.sanctions is not None:
        env[ex.SANCTIONS_ENV] = tuple(sorted(policy.sanctions))
    return env


@dataclass(slots=True)
class _Run:
    policy: Policy
    computed: dict[str, ComputedValue] = field(default_factory=dict[str, ComputedValue])
    fired: list[str] = field(default_factory=list[str])
    modifier_approvers: set[str] = field(default_factory=set[str])
    blocking: list[str] = field(default_factory=list[str])
    # the first matching resolution rule (id, resolution); applied to band decisions only
    resolution_rule: tuple[str, str] | None = None

    def verdict(
        self,
        decision: Decision,
        approvers: frozenset[str] = frozenset(),
        reasons: tuple[str, ...] = (),
        resolution: str | None = None,
        ask_for: tuple[str, ...] = (),
    ) -> PolicyVerdict:
        return PolicyVerdict(
            policy_id=self.policy.policy_id,
            policy_version=self.policy.policy_version,
            decision=decision,
            approvers=approvers,
            approval_level="+".join(sorted(approvers)) or None,
            rule_ids=tuple(sorted(self.fired, key=self.policy.rule_index.__getitem__)),
            computed=dict(self.computed),
            reasons=reasons,
            resolution=resolution,
            ask_for=ask_for,
        )

    def band_resolution(self, rule: TerminalRule) -> str | None:
        """The resolution of a band decision: the first matching resolution rule's (recorded
        as fired), else the band rule's own."""
        if self.resolution_rule is None:
            return rule.resolution
        rule_id, resolution = self.resolution_rule
        self.fired.append(rule_id)
        return resolution

    def terminal(self, rule: TerminalRule) -> PolicyVerdict:
        reasons = (rule.reason,) if rule.reason else ()
        if rule.decision not in BAND_DECISIONS:
            self.fired.append(rule.id)
            approvers = rule.approvers if rule.decision == "escalate" else frozenset[str]()
            return self.verdict(rule.decision, approvers, reasons, rule.resolution, rule.ask_for)
        if rule.decision == "auto_approve" and (self.blocking or self.modifier_approvers):
            # Q3: stop at the auto band; the band itself is not recorded as fired.
            by = ", ".join(self.blocking) or "approver modifiers"
            approvers = frozenset(self.modifier_approvers) or frozenset({DEFAULT_APPROVER})
            why = (f"auto-approval ({rule.id}) blocked by {by}",)
            resolution = self.band_resolution(rule)
            return self.verdict("needs_approval", approvers, why, resolution, rule.ask_for)
        self.fired.append(rule.id)
        approvers = rule.approvers | self.modifier_approvers
        if rule.decision == "needs_approval" and not approvers:
            approvers = frozenset({DEFAULT_APPROVER})
        resolution = self.band_resolution(rule)
        return self.verdict(rule.decision, approvers, reasons, resolution, rule.ask_for)


def _evaluate(policy: Policy, facts: PolicyFacts) -> PolicyVerdict:
    env = _facts_env(policy, facts)
    state = _Run(policy)
    # Pass 1: every compute and approver_modifier rule, in file order, wherever it sits
    # relative to the terminal rules (Q3: EVERY matching modifier counts).
    for rule in policy.rules:
        if isinstance(rule, TerminalRule):
            continue
        try:
            if rule.when is not None and ex.run(rule.when, env) is not True:
                continue
            match rule:
                case ComputeRule():
                    for name, node in rule.assignments:
                        value = ex.run(node, env)
                        if value is None or isinstance(value, tuple):
                            raise ex.ExprRuntimeError(f"{name} is not a scalar value")
                        env[name] = value
                        state.computed[name] = value
                    state.fired.append(rule.id)
                case ModifierRule():
                    state.fired.append(rule.id)
                    state.modifier_approvers |= rule.add_approvers
                    if rule.blocks_auto_approve:
                        state.blocking.append(rule.id)
                case ResolutionRule():
                    if state.resolution_rule is None:  # the first match in file order
                        state.resolution_rule = (rule.id, rule.resolution)
        except ex.ExprRuntimeError as exc:
            raise PolicyError(f"{policy.policy_id} rule {rule.id}: {exc}") from None
    # Pass 2: terminal rules in file order; the first match decides.
    for rule in policy.rules:
        if not isinstance(rule, TerminalRule):
            continue
        try:
            if ex.run(rule.when, env) is True:
                return state.terminal(rule)
        except ex.ExprRuntimeError as exc:
            raise PolicyError(f"{policy.policy_id} rule {rule.id}: {exc}") from None
    return state.verdict("escalate", reasons=("no policy rule matched",))


# --- loading ----------------------------------------------------------------------------------
_TOP_KEYS = frozenset(
    {"policy_id", "version", "currency_basis", "inputs", "rules", "evaluation", "tests"}
)
_RULE_KEYS = frozenset({"id", "kind", "description", "when", "compute", "then"})
_THEN_KEYS = frozenset(
    {"decision", "approvers", "approval_level", "reason", "resolution", "ask_for"}
)
_MODIFIER_THEN_KEYS = frozenset({"add_approvers", "blocks_auto_approve"})
_RESOLUTION_THEN_KEYS = frozenset({"resolution"})
_KINDS = frozenset({"terminal", "compute", "approver_modifier", "resolution"})


def _field_type(model: type[BaseModel], name: str) -> ex.T:
    annotation = model.model_fields[name].annotation
    table: dict[object, ex.T] = {
        bool: ex.T.BOOL,
        int: ex.T.NUM,
        Decimal: ex.T.NUM,
        str: ex.T.STR,
        str | None: ex.T.STR,
        date: ex.T.DATE,
        date | None: ex.T.DATE,
        Money: ex.T.MONEY,
        list[str]: ex.T.STR_LIST,
    }
    if annotation not in table:
        raise PolicyError(f"{model.__name__}.{name}: unsupported fact type {annotation!r}")
    return table[annotation]


def _compile_expr(
    text: object, env: Mapping[str, ex.T], where: str, want: ex.T | None
) -> tuple[ex.Expr, ex.T]:
    source = as_str(text, where)
    try:
        node = ex.parse(source)
        typ = ex.check(node, env)
    except ex.ExprError as exc:
        raise PolicyError(f"{where}: {exc} in {source!r}") from None
    if want is not None and typ != want:
        raise PolicyError(f"{where}: expression must be {want}, got {typ} in {source!r}")
    return node, typ


def _approvers(node: object, where: str) -> frozenset[str]:
    names = as_str_list(node, where)
    unknown = sorted(set(names) - APPROVERS)
    if unknown:
        raise PolicyError(f"{where}: unknown approver(s) {', '.join(unknown)}")
    return frozenset(names)


def _parse_rule(raw: object, index: int, env: dict[str, ex.T], fixed: frozenset[str]) -> Rule:
    data = as_mapping(raw, f"rule #{index + 1}")
    rule_id = as_str(data.get("id"), f"rule #{index + 1}: id")
    where = f"rule {rule_id}"
    reject_unknown_keys(data, _RULE_KEYS, where)
    kind = as_str(data.get("kind", "compute" if "compute" in data else "terminal"), where)
    if kind not in _KINDS:
        raise PolicyError(f"{where}: unknown kind {kind!r}")
    if "when" not in data and "compute" not in data:
        raise PolicyError(f"{where}: a rule needs 'when' or 'compute'")
    when = (
        _compile_expr(data["when"], env, f"{where}: when", ex.T.BOOL)[0] if "when" in data else None
    )

    if kind == "compute":
        if "then" in data:
            raise PolicyError(f"{where}: a compute rule has no 'then'")
        assignments: list[tuple[str, ex.Expr]] = []
        new_types: dict[str, ex.T] = {}
        for name, text in as_mapping(data.get("compute"), f"{where}: compute").items():
            node, typ = _compile_expr(text, env, f"{where}: compute {name}", None)
            if typ in (ex.T.STR_LIST, ex.T.NUM_LIST):
                raise PolicyError(f"{where}: compute {name} must be a scalar, got {typ}")
            if name in fixed:
                raise PolicyError(f"{where}: compute {name} would shadow a fact")
            if when is not None and env.get(name) != typ:
                raise PolicyError(
                    f"{where}: a conditional compute may only re-assign a name defined earlier "
                    f"with the same type ({name})"
                )
            assignments.append((name, node))
            new_types[name] = typ
        if not assignments:
            raise PolicyError(f"{where}: compute is empty")
        env.update(new_types)
        return ComputeRule(rule_id, when, tuple(assignments))

    if "compute" in data:
        raise PolicyError(f"{where}: 'compute' needs kind compute")
    if when is None:
        raise PolicyError(f"{where}: a rule needs 'when' or 'compute'")
    then = as_mapping(data.get("then"), f"{where}: then")

    if kind == "approver_modifier":
        reject_unknown_keys(then, _MODIFIER_THEN_KEYS, f"{where}: then")
        add = _approvers(then.get("add_approvers", []), f"{where}: add_approvers")
        blocks = as_bool(then.get("blocks_auto_approve", False), f"{where}: blocks_auto_approve")
        if not add and not blocks:
            raise PolicyError(f"{where}: a modifier must add approvers or block auto-approval")
        return ModifierRule(rule_id, when, add, blocks)

    if kind == "resolution":
        reject_unknown_keys(then, _RESOLUTION_THEN_KEYS, f"{where}: then")
        resolution = as_str(then.get("resolution"), f"{where}: resolution")
        if not resolution:
            raise PolicyError(f"{where}: a resolution rule needs a resolution")
        return ResolutionRule(rule_id, when, resolution)

    reject_unknown_keys(then, _THEN_KEYS, f"{where}: then")
    decision = as_str(then.get("decision"), f"{where}: decision")
    if decision not in DECISIONS:
        raise PolicyError(f"{where}: unknown decision {decision!r}")
    approvers = _approvers(then.get("approvers", []), f"{where}: approvers")
    if "approval_level" in then:
        level = as_str(then["approval_level"], f"{where}: approval_level")
        approvers |= _approvers(level.split("+"), f"{where}: approval_level")
    if decision == "auto_approve" and approvers:
        raise PolicyError(f"{where}: an auto_approve rule cannot name approvers")
    if decision in ("reject", "needs_info") and approvers:
        raise PolicyError(f"{where}: a {decision} rule cannot name approvers")
    reason = as_str(then["reason"], f"{where}: reason") if "reason" in then else None
    resolution = (
        as_str(then["resolution"], f"{where}: resolution") if "resolution" in then else None
    )
    ask_for = tuple(as_str_list(then.get("ask_for", []), f"{where}: ask_for"))
    return TerminalRule(
        rule_id, when, cast(Decision, decision), approvers, reason, resolution, ask_for
    )


def load_policy(path: Path | str) -> Policy:
    """Load, validate and self-test one policy file. Raises PolicyError naming the file and the
    offending rule/test (fail fast at startup)."""
    path = Path(path)
    data_raw, raw = read_yaml(path)
    data = as_mapping(data_raw, path.name)
    reject_unknown_keys(data, _TOP_KEYS, path.name)
    policy_id = as_str(data.get("policy_id"), f"{path.name}: policy_id")
    where = f"{path.name} ({policy_id})"
    version = as_str(data.get("version"), f"{where}: version (quote it)")
    if not version:
        raise PolicyError(f"{where}: version is empty")
    if as_str(data.get("currency_basis"), f"{where}: currency_basis") != "USD":
        raise PolicyError(f"{where}: currency_basis must be USD")
    mode = data.get("evaluation")
    if mode != EVALUATION_MODE:
        raise PolicyError(f"{where}: evaluation must be {EVALUATION_MODE}, got {mode!r}")
    facts_model = FACTS_BY_POLICY.get(policy_id)
    if facts_model is None:
        raise PolicyError(f"{where}: unknown policy_id (no facts model)")

    fact_types = {name: _field_type(facts_model, name) for name in facts_model.model_fields}
    for name in as_str_list(data.get("inputs", []), f"{where}: inputs"):
        if name not in fact_types:
            raise PolicyError(f"{where}: inputs lists unknown fact {name!r}")

    env = dict(fact_types)
    rules: list[Rule] = []
    seen: set[str] = set()
    raw_rules = as_list(data.get("rules"), f"{where}: rules")
    if not raw_rules:
        raise PolicyError(f"{where}: no rules")
    for index, raw_rule in enumerate(raw_rules):
        try:
            parsed = _parse_rule(raw_rule, index, env, frozenset(fact_types))
        except PolicyError as exc:
            raise PolicyError(f"{where}: {exc}") from None
        if parsed.id in seen:
            raise PolicyError(f"{where}: duplicate rule id {parsed.id}")
        seen.add(parsed.id)
        rules.append(parsed)

    hashed = raw
    sanctions: frozenset[str] | None = None
    if any(_rule_calls(r, "sanctioned") for r in rules):
        # screen against the list next to the policy file, and version the policy with it
        sanctions_path = path.parent / SANCTIONS_FILE_NAME
        if not sanctions_path.is_file():
            raise PolicyError(f"{where}: sanctioned() needs {SANCTIONS_FILE_NAME} next to it")
        sanctions, sanctions_raw = load_sanctions(sanctions_path)
        hashed = raw + sanctions_raw
    digest = hashlib.sha256(hashed).hexdigest()[:12]
    policy = Policy(
        policy_id, version, f"{version}+{digest}", facts_model, tuple(rules), path, sanctions
    )
    _run_inline_tests(policy, data.get("tests", []), where)
    return policy


def _rule_calls(rule: Rule, func: str) -> bool:
    match rule:
        case ComputeRule():
            nodes = [n for _, n in rule.assignments] + ([rule.when] if rule.when else [])
        case ModifierRule() | ResolutionRule() | TerminalRule():
            nodes = [rule.when]
    return any(ex.uses_function(n, func) for n in nodes)


# --- inline tests -----------------------------------------------------------------------------
_TEST_KEYS = frozenset({"name", "facts", "expect"})
_EXPECT_KEYS = frozenset(
    {
        "decision",
        "approvers",
        "approval_level",
        "resolution",
        "rule_ids_include",
        "rule_ids_exclude",
        "reasons_include",
    }
)


def _test_facts(policy: Policy, raw: object, where: str) -> PolicyFacts:
    values = as_mapping(raw, f"{where}: facts")
    model = policy.facts_model
    for name, value in list(values.items()):
        info = model.model_fields.get(name)
        if info is not None and info.annotation is Money and isinstance(value, str):
            currency, _, amount = value.strip().partition(" ")
            try:
                values[name] = Money.from_decimal(amount.strip(), currency)
            except (ValueError, ArithmeticError) as exc:
                raise PolicyError(f"{where}: {name}: bad money {value!r} ({exc})") from None
        elif isinstance(value, int) and not isinstance(value, bool) and name == ex.FX_NAME:
            values[name] = Decimal(value)
    try:
        return model.model_validate(values)
    except ValidationError as exc:
        raise PolicyError(f"{where}: invalid facts: {exc}") from None


# Inline tests check the rules, not the list: a policy that screens runs its examples against
# this fixed list (the scenarios' fictitious destination), so compliance can edit sanctions.yaml
# without editing policy tests. Production evaluation always uses the loaded list.
INLINE_TEST_SANCTIONS: frozenset[str] = frozenset({"restrictedland"})


def _run_inline_tests(policy: Policy, raw_tests: object, where: str) -> None:
    if policy.sanctions is not None:
        policy = replace(policy, sanctions=INLINE_TEST_SANCTIONS)
    for index, raw in enumerate(as_list(raw_tests, f"{where}: tests")):
        test = as_mapping(raw, f"{where}: test #{index + 1}")
        name = as_str(test.get("name"), f"{where}: test #{index + 1}: name")
        tw = f"{where}: inline test {name!r}"
        reject_unknown_keys(test, _TEST_KEYS, tw)
        facts = _test_facts(policy, test.get("facts"), tw)
        expect = as_mapping(test.get("expect"), f"{tw}: expect")
        reject_unknown_keys(expect, _EXPECT_KEYS, f"{tw}: expect")
        try:
            v = policy.evaluate(facts)
        except PolicyError as exc:
            raise PolicyError(f"{tw}: {exc}") from None
        failures: list[str] = []
        if "decision" in expect and v.decision != expect["decision"]:
            failures.append(f"decision {v.decision!r} != expected {expect['decision']!r}")
        if "approvers" in expect:
            want = frozenset(as_str_list(expect["approvers"], f"{tw}: approvers"))
            if v.approvers != want:
                failures.append(f"approvers {sorted(v.approvers)} != expected {sorted(want)}")
        if "approval_level" in expect and v.approval_level != expect["approval_level"]:
            failures.append(f"approval_level {v.approval_level!r} != {expect['approval_level']!r}")
        if "resolution" in expect and v.resolution != expect["resolution"]:
            failures.append(f"resolution {v.resolution!r} != {expect['resolution']!r}")
        for rid in as_str_list(expect.get("rule_ids_include", []), f"{tw}: rule_ids_include"):
            if rid not in v.rule_ids:
                failures.append(f"rule {rid} did not fire (fired: {list(v.rule_ids)})")
        for rid in as_str_list(expect.get("rule_ids_exclude", []), f"{tw}: rule_ids_exclude"):
            if rid in v.rule_ids:
                failures.append(f"rule {rid} fired but must not")
        for text in as_str_list(expect.get("reasons_include", []), f"{tw}: reasons_include"):
            if not any(text in r for r in v.reasons):
                failures.append(f"no reason contains {text!r} (reasons: {list(v.reasons)})")
        if failures:
            raise PolicyError(f"{tw} failed: " + "; ".join(failures))


__all__ = [
    "APPROVERS",
    "DECISIONS",
    "ComputeRule",
    "Decision",
    "ModifierRule",
    "Policy",
    "PolicyVerdict",
    "ResolutionRule",
    "Rule",
    "TerminalRule",
    "load_policy",
]
