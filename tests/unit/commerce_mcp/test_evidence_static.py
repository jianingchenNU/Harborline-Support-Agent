# ruff: noqa: PT018
"""M3.8 static guards on `services/commerce-mcp/src`: the only SQL that reaches schema `app` is the
evidence reader's single SELECT on the view `app.ticket_photo_evidence`; the literal `evidence = 0`
is gone from the claim path. (The commerce-mcp runtime role `mcp_app` has no other privilege in
`app`; this keeps the code from asking for one.)"""

from __future__ import annotations

import ast
import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "services" / "commerce-mcp" / "src" / "commerce_mcp"
APP_NAME = re.compile(r"(?<![\w.])app\.(\w+)")
VIEW = "ticket_photo_evidence"


def _sources() -> dict[Path, str]:
    return {p: p.read_text(encoding="utf-8") for p in sorted(SRC.rglob("*.py"))}


def _docstring_nodes(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                ids.add(id(body[0].value))
    return ids


def _string_literals(path: Path, source: str) -> list[str]:
    tree = ast.parse(source, filename=str(path))
    docs = _docstring_nodes(tree)
    return [
        n.value
        for n in ast.walk(tree)
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs
    ]


def _names_schema_app_otherwise(path: Path, source: str) -> list[str]:
    """`schema="app"` keyword arguments and `search_path` strings naming `app`. A bare "app" in an
    `__all__` list (the ASGI app object of asgi.py) is not a schema."""
    if path.name == "evidence.py":
        return []
    found: list[str] = []
    for node in ast.walk(ast.parse(source, filename=str(path))):
        if (
            isinstance(node, ast.keyword)
            and node.arg in {"schema", "schema_name"}
            and isinstance(node.value, ast.Constant)
            and node.value.value == "app"
        ):
            found.append(f"{node.arg}=app")
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and re.search(r"search_path[^;]*\bapp\b", node.value, re.IGNORECASE)
        ):
            found.append(node.value)
    return found


def test_the_evidence_module_exists_and_is_the_only_file_that_names_schema_app() -> None:
    assert (SRC / "evidence.py").is_file(), "commerce_mcp/evidence.py does not exist"
    for path, source in _sources().items():
        literals = _string_literals(path, source)
        names = [m for lit in literals for m in APP_NAME.findall(lit)]
        if path.name == "evidence.py":
            assert names, "the evidence reader must name app.ticket_photo_evidence"
        else:
            assert names == [], f"{path.name} names schema app in a string: {names}"
        assert not _names_schema_app_otherwise(path, source), path.name


def test_the_only_app_relation_named_is_the_evidence_view_in_one_select() -> None:
    path = SRC / "evidence.py"
    source = path.read_text(encoding="utf-8")
    literals = _string_literals(path, source)
    named = [m for lit in literals for m in APP_NAME.findall(lit)]
    assert named == [VIEW], named  # one reference, and only this view
    sql = [lit for lit in literals if APP_NAME.search(lit)]
    assert len(sql) == 1
    statement = " ".join(sql[0].split()).lower()
    assert statement.startswith("select")
    assert "count(distinct sha256)" in statement
    assert "from app.ticket_photo_evidence" in statement
    assert not re.search(r"\b(insert|update|delete|truncate|drop|alter|grant|join)\b", statement)
    # both filters are bound parameters, never interpolated into the text
    assert statement.count(":") >= 2 or statement.count("$") >= 2 or statement.count("%(") >= 2
    assert "{" not in sql[0] and "%s" not in sql[0]


def test_evidence_is_no_longer_a_literal_zero_in_the_claim_path() -> None:
    source = (SRC / "writes.py").read_text(encoding="utf-8")
    assert not re.search(r"\bevidence\s*=\s*0\b", source)
    assert not re.search(r"evidence_photos_count\s*=\s*0\b", source)
    assert re.search(r"\.count\(\s*ticket_id=", source), "the claim path must read the reader"
