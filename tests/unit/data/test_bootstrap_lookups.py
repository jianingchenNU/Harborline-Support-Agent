"""`_find_one` in scripts/odoo/bootstrap_shell.py: lookups must be unambiguous, never silent.

The script runs inside `odoo shell`, so the helper is extracted with `ast` and exec'd against a
fake env (same approach as test_company_identity.py).
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "odoo" / "bootstrap_shell.py"
TEXT = SCRIPT.read_text(encoding="utf-8")


def _find_one() -> Any:
    tree = ast.parse(TEXT)
    funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_find_one"]
    assert funcs, (
        "bootstrap_shell.py must define a module-level _find_one(env, model, domain, what)"
    )
    module = ast.Module(body=[funcs[0]], type_ignores=[])
    ns: dict[str, Any] = {}
    exec(compile(module, str(SCRIPT), "exec"), ns)  # noqa: S102 - trusted repo source
    return ns["_find_one"]


class _Model:
    def __init__(self, records: list[object]) -> None:
        self.records = records
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def search(self, *args: Any, **kwargs: Any) -> list[object]:
        self.calls.append((args, kwargs))
        return self.records


class _Env:
    def __init__(self, records: list[object]) -> None:
        self.model = _Model(records)

    def __getitem__(self, name: str) -> _Model:
        assert name == "res.country"
        return self.model


DOMAIN = [("code", "=", "CN")]


@pytest.mark.parametrize("count", [0, 2, 3])
def test_find_one_raises_unless_exactly_one(count: int) -> None:
    env = _Env([object() for _ in range(count)])
    with pytest.raises(RuntimeError) as exc:
        _find_one()(env, "res.country", DOMAIN, "country CN")
    assert "country CN" in str(exc.value)
    assert str(count) in str(exc.value)


def test_find_one_returns_the_single_record_and_searches_without_limit() -> None:
    rec = object()
    env = _Env([rec])
    assert _find_one()(env, "res.country", DOMAIN, "country CN") is rec
    args, kwargs = env.model.calls[0]
    assert args == (DOMAIN,)
    assert "limit" not in kwargs


def test_helper_is_defined_before_first_use() -> None:
    assert "def _find_one(" in TEXT
    assert TEXT.index("def _find_one(") < TEXT.index("_find_one(env")


def test_country_and_state_lookups_use_the_helper() -> None:
    assert TEXT.count("_find_one(env") >= 2
    assert '"res.country"' in TEXT
    assert '"res.country.state"' in TEXT
    # no limit=1 left on the country/state searches
    for line in TEXT.splitlines():
        if "res.country" in line:
            assert "limit=1" not in line, line
    assert 'env["res.country"].search' not in TEXT
    assert 'env["res.country.state"].search' not in TEXT
