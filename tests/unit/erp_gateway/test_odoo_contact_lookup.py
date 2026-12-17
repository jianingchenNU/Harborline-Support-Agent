# ruff: noqa: PT018
"""OdooAdapter.find_contact_by_email over the mock JSON-2 transport (M3 gate round 1, BLOCKER-1).

Odoo's `=ilike` treats `%` and `_` as wildcards and `\\` as the escape character. The adapter
must never let the sender's address act as a pattern, and must compare the stored address
itself (defence in depth). The mock below evaluates `=ilike` the way Odoo does (SQL ILIKE with
backslash escapes), so the test asserts the PROPERTY, not one spelling of the domain.
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from test_odoo_adapter import Odoo, make

ANNA = "anna.berg@x.example"


def ilike_matches(cell: str, pattern: str) -> bool:
    """Reference `=ilike`: `%` any run, `_` any one char, `\\c` the literal c; case-insensitive."""
    out: list[str] = []
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "\\" and i + 1 < len(pattern):
            out.append(re.escape(pattern[i + 1]))
            i += 2
            continue
        out.append(".*" if ch == "%" else "." if ch == "_" else re.escape(ch))
        i += 1
    return re.fullmatch("".join(out), cell, flags=re.IGNORECASE | re.DOTALL) is not None


def _partner(pid: int, email: str, ref: str) -> dict[str, Any]:
    return {
        "id": pid,
        "name": ref,
        "ref": ref,
        "is_company": False,
        "parent_id": [5, "Nordhavn Interiors ApS"],
        "commercial_partner_id": [5, "Nordhavn Interiors ApS"],
        "email": email,
        "phone": False,
        "function": False,
        "x_support_verified": True,
    }


class PatternOdoo(Odoo):
    """res.partner `email` terms are evaluated with the reference `=ilike` / `=` semantics."""

    def __init__(self, *emails: str, fixed_email: str | None = None) -> None:
        super().__init__()
        self.rows["res.partner"] = [r for r in self.rows["res.partner"] if r.get("is_company")] + [
            _partner(40 + i, e, f"C-{i}") for i, e in enumerate(emails)
        ]
        self.fixed_email = fixed_email  # the server returns this stored address regardless

    def _serve(self, model: str, method: str, body: dict[str, Any]) -> Any:
        if model != "res.partner" or method != "search_read":
            return super()._serve(model, method, body)
        terms = [t for t in body.get("domain") or [] if isinstance(t, (list, tuple))]
        email_terms = [t for t in terms if t[0] == "email"]
        hits = []
        for row in self.rows["res.partner"]:
            if row.get("is_company"):
                continue
            ok = True
            for _f, op, value in email_terms:
                cell = str(row["email"])
                if op == "=ilike":
                    ok = ok and ilike_matches(cell, str(value))
                elif op == "=":
                    ok = ok and cell == value
                else:
                    ok = ok and cell.lower() == str(value).lower()
            if ok:
                hits.append(dict(row))
        if self.fixed_email is not None:
            hits = [{**r, "email": self.fixed_email} for r in hits]
        return hits[: body["limit"]] if body.get("limit") else hits


def _adapter(odoo: Odoo) -> Any:
    return make(odoo)[2]


@pytest.mark.parametrize(
    "query",
    [
        "anna_berg@x.example",
        "anna.berg@x_example",
        "%@x.example",
        "anna.berg@%",
        "%",
        "_",
        "anna.berg@x.exampl_",
        "anna.berg@x.example\\",
        "anna.berg\\@x.example",
        "anna\\.berg@x.example",
    ],
)
async def test_a_pattern_in_the_address_finds_nothing(query: str) -> None:
    odoo = PatternOdoo(ANNA, "carl.berg@x.example")
    assert await _adapter(odoo).find_contact_by_email(query) is None


@pytest.mark.parametrize("query", [ANNA, "  Anna.BERG@X.example \n", ANNA.upper()])
async def test_the_exact_address_is_found_in_any_case_with_outer_whitespace(query: str) -> None:
    odoo = PatternOdoo(ANNA, "carl.berg@x.example")
    contact = await _adapter(odoo).find_contact_by_email(query)
    assert contact is not None and contact.email.lower() == ANNA


async def test_an_address_with_a_real_underscore_is_found_only_by_itself() -> None:
    odoo = PatternOdoo("lars_holm@x.example")
    adapter = _adapter(odoo)
    assert await adapter.find_contact_by_email("lars_holm@x.example") is not None
    assert await adapter.find_contact_by_email("lars.holm@x.example") is None
    assert await adapter.find_contact_by_email("larsXholm@x.example") is None


@pytest.mark.parametrize("query", ["anna_berg@x.example", "100%@x.example", "a.b@x.example"])
async def test_the_value_sent_matches_only_the_literal_address(query: str) -> None:
    """Whatever operator is used, interpreted as Odoo would, the sent value selects exactly the
    stored rows equal to the (lower-cased) query and no lookalike."""
    stored = [
        query,
        "anna.berg@x.example",
        "annaXberg@x.example",
        "100X@x.example",
        "aXb@x.example",
    ]
    odoo = PatternOdoo(*stored)
    await _adapter(odoo).find_contact_by_email(query)
    (body,) = odoo.bodies("res.partner", "search_read")
    (term,) = [t for t in body["domain"] if isinstance(t, list) and t[0] == "email"]
    _field, op, value = term
    assert op in {"=", "=ilike"}
    emails = [r["email"] for r in odoo.rows["res.partner"] if not r.get("is_company")]
    matched = [e for e in emails if (e == value if op == "=" else ilike_matches(e, str(value)))]
    assert matched == [query.lower()] or (op == "=ilike" and matched == [query])


async def test_the_email_field_is_requested() -> None:
    odoo = PatternOdoo(ANNA)
    await _adapter(odoo).find_contact_by_email(ANNA)
    (body,) = odoo.bodies("res.partner", "search_read")
    assert "email" in body["fields"]


@pytest.mark.parametrize("stored", ["anna_berg@x.example", "someone.else@x.example", "", "x"])
async def test_a_row_whose_stored_email_differs_from_the_query_is_not_found(stored: str) -> None:
    """Defence in depth: even if the server returned a row, the adapter compares the stored
    address with the query after strip().lower()."""
    odoo = PatternOdoo(ANNA, fixed_email=stored)
    assert await _adapter(odoo).find_contact_by_email(ANNA) is None


async def test_a_row_whose_stored_email_equals_the_query_up_to_case_is_returned() -> None:
    odoo = PatternOdoo(ANNA, fixed_email="Anna.Berg@X.Example")
    contact = await _adapter(odoo).find_contact_by_email(" anna.berg@x.example ")
    assert contact is not None and contact.email == "Anna.Berg@X.Example"


async def test_the_reference_matcher_itself() -> None:
    assert ilike_matches("anna.berg@x.example", "anna_berg@x.example")
    assert not ilike_matches("anna.berg@x.example", "anna\\_berg@x.example")
    assert ilike_matches("anna_berg@x.example", "anna\\_berg@x.example")
    assert ilike_matches("a%b", "a\\%b") and not ilike_matches("aXb", "a\\%b")
