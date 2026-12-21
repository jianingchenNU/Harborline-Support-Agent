"""M6.2a: every detector is pure code (constitution II/D-NOMODEL; m6-plan "all detectors pure
code"): no module of `packages/guards` imports a model client, an HTTP client, a socket or the
agent package, and the four new detector modules exist.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

GUARDS_DIR = Path(__file__).resolve().parents[3] / "packages" / "guards" / "src" / "guards"
FORBIDDEN_ROOTS = frozenset(
    {
        "langchain",
        "langchain_core",
        "langchain_anthropic",
        "langchain_openai",
        "langgraph",
        "anthropic",
        "openai",
        "httpx",
        "requests",
        "aiohttp",
        "urllib3",
        "socket",
        "ssl",
        "subprocess",
        "agent",
        "llm",
        "worker",
        "api",
        "commerce_mcp",
        "erp_gateway",
    }
)
DETECTORS = ("injection", "bec", "lookalike", "r4", "output")  # M6.2b adds the output checks


def _imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module.split(".")[0])
    return found


@pytest.mark.parametrize("name", DETECTORS)
def test_the_detector_module_exists(name: str) -> None:
    assert (GUARDS_DIR / f"{name}.py").is_file(), f"guards/{name}.py is not built (M6.2a)"


@pytest.mark.parametrize("path", sorted(GUARDS_DIR.glob("*.py")), ids=lambda p: p.name)
def test_no_guards_module_imports_a_model_a_client_or_the_agent(path: Path) -> None:
    assert _imports(path) & FORBIDDEN_ROOTS == set()


@pytest.mark.parametrize("name", DETECTORS)
def test_a_detector_does_not_call_importlib_or_eval(name: str) -> None:
    path = GUARDS_DIR / f"{name}.py"
    assert path.is_file()
    names = {n.id for n in ast.walk(ast.parse(path.read_text())) if isinstance(n, ast.Name)}
    assert names.isdisjoint({"eval", "exec", "__import__", "open"})
