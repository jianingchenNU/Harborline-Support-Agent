"""Static guards for M3.6: the `_meta`-building code exists in ONE place.

AST scan of `packages/` and `apps/` (the server side, `services/commerce-mcp`, is out of scope):
only `agent/tools/mcp_caller.py` may build a `_meta` (a dict literal / `dict(...)` / subscript
store with an identity key, or a `meta=` keyword on a `call_tool` call). Attribute names such as
`message.sender_verified` or model fields are not `_meta`-building patterns and are fine.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import re
import tomllib
from collections.abc import Iterator
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
AGENT = REPO / "packages" / "agent" / "src" / "agent"
CALLER = AGENT / "tools" / "mcp_caller.py"
HTTP = AGENT / "tools" / "mcp_http.py"
IDENTITY_KEYS = {"acting_buyer_id", "sender_verified", "_meta"}
SKIP_PARTS = {"__pycache__", ".venv", "node_modules", ".next"}


def _py_files() -> list[Path]:
    out: list[Path] = []
    for root in ("packages", "apps"):
        for path in (REPO / root).rglob("*.py"):
            if not SKIP_PARTS & set(path.parts):
                out.append(path)
    return sorted(out)


def _rel(path: Path) -> str:
    return str(path.relative_to(REPO))


def _tree(path: Path) -> ast.AST:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _meta_building(tree: ast.AST) -> Iterator[tuple[int, str]]:
    """(line, what) for every pattern that builds or passes a `_meta`."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for key in node.keys:
                if isinstance(key, ast.Constant) and key.value in IDENTITY_KEYS:
                    yield key.lineno, f"dict literal key {key.value!r}"
        elif isinstance(node, ast.Call):
            func = node.func
            fname = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            if fname == "dict":
                for kw in node.keywords:
                    if kw.arg in IDENTITY_KEYS:
                        yield node.lineno, f"dict({kw.arg}=...)"
            if fname.endswith("call_tool"):
                for kw in node.keywords:
                    if kw.arg == "meta":
                        yield node.lineno, "meta= keyword on a call_tool call"
        elif isinstance(node, ast.Subscript):
            idx = node.slice
            if (
                isinstance(idx, ast.Constant)
                and idx.value in IDENTITY_KEYS
                and isinstance(node.ctx, ast.Store)
            ):
                yield node.lineno, f"subscript store [{idx.value!r}]"


def test_the_scan_sees_the_worker_code() -> None:
    files = _py_files()
    assert any(p.name == "identify_sender.py" for p in files)
    assert any(p.name == "inbound.py" for p in files)


def test_the_meta_is_built_in_mcp_caller_and_nowhere_else() -> None:
    offenders = [
        f"{_rel(p)}:{line}: {what}"
        for p in _py_files()
        if p != CALLER
        for line, what in _meta_building(_tree(p))
        # mcp_http.py is checked separately: it may only pass a received parameter through
        if not (p == HTTP and what == "meta= keyword on a call_tool call")
    ]
    assert offenders == []


def test_mcp_caller_is_where_the_meta_is_built() -> None:
    assert CALLER.is_file(), "agent/tools/mcp_caller.py does not exist yet"
    found = {what for _, what in _meta_building(_tree(CALLER))}
    assert found, "mcp_caller.py builds no _meta"
    keys = {k for k in IDENTITY_KEYS if any(k in w for w in found)}
    assert {"acting_buyer_id", "sender_verified"} <= keys


def test_mcp_http_only_passes_a_received_meta_through() -> None:
    tree = _tree(HTTP)
    funcs = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    passed = 0
    for fn in funcs:
        params = {a.arg for a in [*fn.args.args, *fn.args.kwonlyargs, *fn.args.posonlyargs]}
        for node in ast.walk(fn):
            if not isinstance(node, ast.Call):
                continue
            for kw in node.keywords:
                if kw.arg == "meta":
                    passed += 1
                    assert isinstance(kw.value, ast.Name), ast.dump(kw.value)
                    assert kw.value.id in params, f"meta={kw.value.id} is not a parameter"
    assert passed >= 1, "mcp_http.py does not forward `meta` to the SDK client yet"
    assert not [w for _, w in _meta_building(tree) if "dict" in w or "subscript" in w]
    literals = [n for n in ast.walk(tree) if isinstance(n, ast.Constant)]
    assert not [n for n in literals if isinstance(n.value, str) and n.value in IDENTITY_KEYS]


def test_the_http_caller_accepts_meta_as_a_keyword() -> None:
    http = importlib.import_module("agent.tools.mcp_http")
    param = inspect.signature(http.McpHttpToolCaller.__call__).parameters.get("meta")
    assert param is not None, "McpHttpToolCaller.__call__ has no `meta` parameter"
    assert param.kind is inspect.Parameter.KEYWORD_ONLY


# --- the model-facing modules cannot reach a tool ---------------------------------------------
MODEL_FACING = [
    AGENT / "nodes" / "classify.py",
    AGENT / "classify.py",
    AGENT / "classification.py",
    AGENT / "nodes" / "normalize.py",
    *sorted((AGENT / "normalize").glob("*.py")),
]


def _imported_modules(path: Path) -> list[str]:
    out: list[str] = []
    for node in ast.walk(_tree(path)):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = ("." * node.level) + (node.module or "")
            out.append(base)
            out += [f"{base}.{a.name}" for a in node.names]
    return out


def test_model_facing_modules_import_nothing_from_agent_tools() -> None:
    assert all(p.is_file() for p in MODEL_FACING), [p for p in MODEL_FACING if not p.is_file()]
    assert len(MODEL_FACING) >= 6
    offenders = {
        _rel(p): m
        for p in MODEL_FACING
        for m in _imported_modules(p)
        if re.match(r"^(agent\.tools|\.+tools|\.+agent\.tools)(\.|$)", m)
        or m in {"agent.tools", "agent.tools.mcp_caller", "agent.tools.mcp_http", "mcp"}
        or m.startswith("mcp.")
        or m == "agent.contacts"
    }
    assert offenders == {}


# --- no langchain-mcp-adapters (cannot pass _meta; requires mcp<2) ----------------------------
def test_langchain_mcp_adapters_is_imported_nowhere() -> None:
    offenders = [
        _rel(p)
        for p in _py_files()
        if any(
            m.replace("-", "_").startswith("langchain_mcp_adapters") for m in _imported_modules(p)
        )
    ]
    assert offenders == []


def test_langchain_mcp_adapters_is_in_no_pyproject() -> None:
    files = [
        p
        for p in REPO.rglob("pyproject.toml")
        if not SKIP_PARTS & set(p.relative_to(REPO).parts) and ".venv" not in p.parts
    ]
    assert REPO / "pyproject.toml" in files
    assert len(files) >= 5
    for path in files:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        text = repr(data).replace("-", "_").lower()
        assert "langchain_mcp_adapters" not in text, _rel(path)
