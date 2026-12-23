# ruff: noqa: F811
"""M6 gate 4: the pin that covers the time until the model judges money statements (M8).

Owner ruling 2026-12-22 (quoted): "every SOP with a money policy has default autonomy L0, and no
setting, argument or environment variable raises it. So a reply about a claim, refund or credit is
always seen by a person before it is sent."

B1 the registry, B2 the running system's composition, B3 the send decision. Every check is a
function, and each is also shown to fail on a changed copy (a registry file, a fake composition, a
fake source), without changing product code. The set of money SOPs is derived from the code's own
tables; no SOP id is typed into a check.
"""

from __future__ import annotations

import ast
import dataclasses
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml
from hypothesis import given, settings
from hypothesis import strategies as st
from test_m64_worker_start import stub_collaborators, worker_env  # noqa: F401  (pytest fixture)

from agent.nodes.draft_reply import draft_kind
from agent.nodes.risk_gate import MONEY_ACTIONS
from agent.nodes.send_gate import run_autonomy
from agent.send_policy import ACTIONS, SendFacts, decide_send
from common.config import Settings, get_settings
from policy.actions import TIERS
from policy.sops.registry import (
    NO_POLICY,
    POLICYLESS_ACTIONS,
    REGISTRY_FILE,
    WRITE_TOOLS,
    SopRegistry,
    SopSpec,
    default_sop_registry,
    load_sop_registry,
)

REPO = Path(__file__).resolve().parents[3]
# the write tools the policy engine decides about: every one but the three policy-less ones
MONEY_TOOLS = WRITE_TOOLS - POLICYLESS_ACTIONS
RUN_KINDS = ("reply", "clarifying_question", "decline")


def is_money(spec: SopSpec) -> bool:
    return spec.policy_id != NO_POLICY or bool(MONEY_TOOLS & set(spec.actions))


def money_sops(registry: SopRegistry) -> list[SopSpec]:
    return [s for s in registry.specs() if is_money(s)]


def above_l0(registry: SopRegistry) -> list[str]:
    return [s.sop_id for s in money_sops(registry) if s.default_autonomy != "L0"]


def changed_registry(tmp_path: Path, change: Any) -> SopRegistry:
    data = yaml.safe_load(REGISTRY_FILE.read_text(encoding="utf-8"))
    change(data["sops"])
    path = tmp_path / "registry.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return load_sop_registry(path)


# --- B1: the registry -----------------------------------------------------------------------------
def test_the_money_tools_are_the_ones_the_code_names() -> None:
    assert MONEY_ACTIONS <= MONEY_TOOLS
    assert {name for name, tier in TIERS.items() if tier == "R3"} <= MONEY_TOOLS
    assert {"create_claim", "cancel_order", "request_order_change"} <= MONEY_TOOLS


def test_every_sop_with_a_money_policy_or_a_money_action_is_l0() -> None:
    registry = default_sop_registry()
    assert money_sops(registry), "the derivation found no money SOP"
    assert above_l0(registry) == []


def test_a_money_sop_raised_in_the_registry_is_found(tmp_path: Path) -> None:
    for sop in [s.sop_id for s in money_sops(default_sop_registry())]:

        def raise_it(sops: dict[str, Any], sop_id: str = sop) -> None:
            sops[sop_id]["default_autonomy"] = "L1"

        assert above_l0(changed_registry(tmp_path, raise_it)) == [sop]


@pytest.mark.parametrize("tool", sorted(MONEY_TOOLS))
def test_a_new_money_sop_added_at_l1_is_found(tmp_path: Path, tool: str) -> None:
    def add(sops: dict[str, Any]) -> None:
        money = next(v for v in sops.values() if v["policy_id"] != NO_POLICY)
        sops["SOP-NEW-99"] = {**money, "actions": [tool], "default_autonomy": "L1"}

    assert above_l0(changed_registry(tmp_path, add)) == ["SOP-NEW-99"]


def test_a_new_sop_with_a_money_policy_and_no_action_added_at_l2_is_found(tmp_path: Path) -> None:
    def add(sops: dict[str, Any]) -> None:
        money = next(v for v in sops.values() if v["policy_id"] != NO_POLICY)
        sops["SOP-NEW-98"] = {**money, "actions": [], "default_autonomy": "L2"}

    assert above_l0(changed_registry(tmp_path, add)) == ["SOP-NEW-98"]


# --- B2: the running system never raises it -------------------------------------------------------
def composition_problems(deps: Any) -> list[str]:
    """What is wrong with a composed `GraphDeps` for the pin."""
    found: list[str] = []
    if deps.autonomy_for is not None:
        found.append("autonomy_for is set")
    for spec in money_sops(default_sop_registry()):
        state: Any = {"sop_results": [{"sop_id": spec.sop_id, "intent": "any"}]}
        level = run_autonomy(state, deps.autonomy_for)
        if level != "L0":
            found.append(f"{spec.sop_id} runs at {level}")
    return found


def hostile_names() -> list[str]:
    registry = default_sop_registry()
    words = ["", "DEFAULT", "AGENT", "SOP", "WORKER", "HARBORLINE", "REFUND", "CLAIM", "CREDIT"]
    words += [sop_id.replace("-", "_") for sop_id in registry.ids()]
    words += [name.upper() for name in Settings.model_fields]
    names = [f"{w}_AUTONOMY" if w else "AUTONOMY" for w in words]
    return [*names, "AUTONOMY_LEVEL", "AUTONOMY_FOR", "DEFAULT_AUTONOMY_LEVEL"]


async def composed(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The `GraphDeps` the worker's own `on_startup` builds, under a hostile environment."""
    import worker.main as wm

    for name in hostile_names():
        monkeypatch.setenv(name, "L3")
    get_settings.cache_clear()
    captured = stub_collaborators(monkeypatch)
    await wm.on_startup({})
    (deps,) = captured
    return deps


async def test_the_worker_composes_no_autonomy_under_a_hostile_environment(
    worker_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert composition_problems(await composed(monkeypatch)) == []


def hostile_settings(base: Settings) -> Settings:
    """Every settings field that can carry a free value carries a hostile one."""
    update: dict[str, Any] = {}
    for name, field in Settings.model_fields.items():
        if name in ("environment", "model_mode", "erp_adapter", "otel_exporter", "fixed_now"):
            continue
        if field.annotation in (str, str | None):
            update[name] = "L3"
        elif field.annotation is bool:
            update[name] = True
        elif name.endswith("auto_execute_actions"):
            update[name] = frozenset(WRITE_TOOLS)
    for name in ("checkpoint_database_url", "database_url", "valkey_url"):
        update[name] = getattr(base, name)
    update["approval_signing_key_file"] = None  # the worker refuses to start with it
    return base.model_copy(update=update)


async def test_no_value_of_the_settings_makes_the_worker_compose_an_autonomy(
    worker_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    import worker.main as wm

    captured = stub_collaborators(monkeypatch)
    settings_ = hostile_settings(get_settings())
    await wm.start({}, settings_)
    (deps,) = captured
    assert deps.auto_execute_actions == WRITE_TOOLS, "the hostile settings were in effect"
    assert composition_problems(deps) == []


async def test_a_composition_that_reads_a_level_is_found(
    worker_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    deps = await composed(monkeypatch)
    raised = dataclasses.replace(deps, autonomy_for=lambda _intent: "L3")
    problems = composition_problems(raised)
    assert "autonomy_for is set" in problems
    assert len(problems) > 1


def named(names: Iterable[str]) -> list[str]:
    return sorted(n for n in names if "autonom" in n.lower())


def settings_names(model: Any) -> list[str]:
    names: list[str] = []
    for name, field in model.model_fields.items():
        names += [name, str(field.alias or ""), str(field.validation_alias or "")]
    return names


def strings_of(node: object) -> Iterable[str]:
    if isinstance(node, Mapping):
        for key, value in node.items():  # pyright: ignore[reportUnknownVariableType]
            yield from strings_of(key)  # pyright: ignore[reportUnknownArgumentType]
            yield from strings_of(value)  # pyright: ignore[reportUnknownArgumentType]
    elif isinstance(node, list):
        for item in node:  # pyright: ignore[reportUnknownVariableType]
            yield from strings_of(item)  # pyright: ignore[reportUnknownArgumentType]
    elif isinstance(node, str):
        yield node


def env_lines(text: str) -> list[str]:
    """The variable names of an env file, commented-out ones too."""
    names: list[str] = []
    for line in text.splitlines():
        head, eq, _ = line.lstrip("# \t").partition("=")
        if eq and " " not in head.strip():
            names.append(head.strip())
    return names


def test_no_settings_field_compose_key_or_env_example_line_names_an_autonomy_level() -> None:
    assert named(settings_names(Settings)) == []
    composes = sorted((REPO / "infra").glob("compose*.y*ml"))
    assert composes
    for path in composes:
        assert named(strings_of(yaml.safe_load(path.read_text("utf-8")))) == [], path.name
    names = env_lines((REPO / ".env.example").read_text("utf-8"))
    assert names, "no variable was read from the example file"
    assert named(names) == []


def test_those_name_checks_find_an_autonomy_name() -> None:
    class Fake(Settings):
        sop_autonomy: str = "L0"

    assert named(settings_names(Fake)) == ["sop_autonomy"]
    compose = {"services": {"worker": {"environment": {"AGENT_AUTONOMY": "${X:-L3}"}}}}
    assert named(strings_of(compose)) == ["AGENT_AUTONOMY"]
    assert named(env_lines("A=1\n# DEFAULT_AUTONOMY=L3\n")) == ["DEFAULT_AUTONOMY"]


SOURCE_ROOTS = ("packages", "apps", "services", "scripts")
OPTION_CALLS = frozenset({"add_argument", "option", "Option", "Argument"})
ENV_CALLS = frozenset({"getenv", "environ.get", "os.getenv", "os.environ.get"})


def sources() -> list[Path]:
    skip = {".venv", "node_modules", "__pycache__"}
    return sorted(
        p for root in SOURCE_ROOTS for p in (REPO / root).rglob("*.py") if not skip & set(p.parts)
    )


def source_problems(source: str) -> list[str]:
    """`autonomy_for=` other than None or the graph nodes' pass-through, a `**` into GraphDeps,
    an assignment to `autonomy_for`, a CLI option or environment read that names an autonomy."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            called = ast.unparse(node.func)
            last = called.rsplit(".", 1)[-1]
            for kw in node.keywords:
                if kw.arg == "autonomy_for" and not _passes(kw.value, last):
                    found.append(f"line {node.lineno}: autonomy_for={ast.unparse(kw.value)}")
                if kw.arg is None and last == "GraphDeps":
                    found.append(f"line {node.lineno}: ** into GraphDeps")
            if last in OPTION_CALLS or called in ENV_CALLS:
                for arg in [*node.args, *(k.value for k in node.keywords)]:
                    if isinstance(arg, ast.Constant) and "autonom" in str(arg.value).lower():
                        found.append(f"line {node.lineno}: {called}({arg.value!r})")
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Attribute) and target.attr == "autonomy_for":
                    found.append(f"line {node.lineno}: assigns {ast.unparse(target)}")
        elif isinstance(node, ast.Subscript) and _reads_an_autonomy(node):
            found.append(f"line {node.lineno}: reads {ast.unparse(node)}")
    return found


def _reads_an_autonomy(node: ast.Subscript) -> bool:
    name = ast.unparse(node.slice).lower()
    return ast.unparse(node.value).endswith("environ") and "autonom" in name


def _passes(value: ast.expr, called: str) -> bool:
    """None, or (never into GraphDeps) the deps' own value handed on."""
    if isinstance(value, ast.Constant):
        return value.value is None
    if called in ("GraphDeps", "replace"):
        return False
    return ast.unparse(value) in ("ctx.deps.autonomy_for", "deps.autonomy_for", "autonomy_for")


def test_no_product_module_hands_an_autonomy_to_the_graph() -> None:
    paths = sources()
    assert any(p.name == "main.py" and "worker" in p.parts for p in paths)
    found = [
        f"{p.relative_to(REPO)} {problem}"
        for p in paths
        for problem in source_problems(p.read_text(encoding="utf-8"))
    ]
    assert found == []


@pytest.mark.parametrize(
    "source",
    [
        "GraphDeps(autonomy_for=lambda i: 'L3')",
        "GraphDeps(autonomy_for=settings.autonomy_for)",
        "GraphDeps(autonomy_for=autonomy_for)",
        "GraphDeps(**extra)",
        "dataclasses.replace(deps, autonomy_for=deps.autonomy_for)",
        "autonomy_of(sop, autonomy_for=levels.get)",
        "deps.autonomy_for = levels.get",
        "parser.add_argument('--autonomy')",
        "level = os.getenv('AGENT_AUTONOMY')",
        "level = os.environ['AGENT_AUTONOMY']",
    ],
)
def test_that_source_check_finds_a_raising_line(source: str) -> None:
    assert source_problems(source), source


# --- B3: what those deps decide -------------------------------------------------------------------
def state_of(*sop_ids: str) -> Any:
    return {"sop_results": [{"sop_id": s, "intent": "any"} for s in sop_ids]}


def sent_cases(level: str) -> list[tuple[str, str]]:
    """The (draft kind, action) pairs that would not be held for review at this level."""
    cases: list[tuple[str, str]] = []
    for kind in RUN_KINDS:
        for action in sorted(ACTIONS):
            got = decide_send(SendFacts(autonomy=level, draft_kind=kind, action=action))
            if got.send or got.reason != "autonomy_review":
                cases.append((kind, action))
    return cases


def test_every_reply_of_a_money_sop_is_held_for_review() -> None:
    for spec in money_sops(default_sop_registry()):
        level = run_autonomy(state_of(spec.sop_id), None)
        assert level == "L0", spec.sop_id
        assert sent_cases(level) == [], spec.sop_id


def test_a_money_sop_beside_any_other_sop_holds_the_reply() -> None:
    registry = default_sop_registry()
    others = [s.sop_id for s in registry.specs() if not is_money(s)]
    assert {registry.get(s).default_autonomy for s in others} >= {"L1", "L2"}
    for money in money_sops(registry):
        for other in others:
            for ids in ((money.sop_id, other), (other, money.sop_id)):
                assert run_autonomy(state_of(*ids), None) == "L0", ids


def test_a_raised_level_would_let_replies_out() -> None:
    """The check above can fail: at L1 these cases are not held."""
    for level in ("L1", "L2", "L3"):
        assert sent_cases(level), level
    spec = money_sops(default_sop_registry())[0]
    assert run_autonomy(state_of(spec.sop_id), lambda _i: "L1") == "L1"


@settings(max_examples=200, deadline=None)
@given(
    state=st.fixed_dictionaries(
        {},
        optional={
            "review_reason": st.sampled_from([None, "needs_info", "autonomy_review"]),
            "approval_outcome": st.sampled_from([None, "approved", "rejected"]),
            "draft": st.just({"kind": "holding_reply"}),
        },
    ),
    ask_for=st.lists(st.sampled_from(["order", "claim_lines"]), max_size=2),
)
def test_a_run_never_drafts_the_kind_that_skips_the_autonomy_row(
    state: dict[str, Any], ask_for: list[str]
) -> None:
    assert draft_kind(state, ask_for) in RUN_KINDS
