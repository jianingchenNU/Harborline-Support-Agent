"""tests/fakes/erp_bank.py: the pure parts and the idempotent shell call (no docker)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from fakes.erp_bank import ACC_NUMBER, SCRIPT, ensure_partner_bank, parse_bank_id, shell_argv


def test_parse_bank_id_reads_the_marker_line() -> None:
    assert parse_bank_id("noise\nHL_BANK_ID=42\nmore") == 42


def test_parse_bank_id_requires_the_marker() -> None:
    with pytest.raises(AssertionError):
        parse_bank_id("nothing here")


def test_script_is_idempotent_by_acc_number_and_commits() -> None:
    assert f"('acc_number', '=', {ACC_NUMBER!r})" in SCRIPT
    assert SCRIPT.index("search(") < SCRIPT.index("create(")
    assert "env.cr.commit()" in SCRIPT


def test_ensure_partner_bank_pipes_script_into_odoo_shell() -> None:
    calls: list[tuple[Any, dict[str, Any]]] = []

    def fake_run(argv: Any, **kw: Any) -> Any:
        calls.append((argv, kw))
        return SimpleNamespace(stdout="HL_BANK_ID=7\n")

    assert ensure_partner_bank("odoo", run=fake_run) == 7
    argv, kw = calls[0]
    assert argv == shell_argv("odoo")
    assert "shell" in argv
    assert "--no-http" in argv
    assert kw["input"] == SCRIPT
    assert kw["check"] is True
