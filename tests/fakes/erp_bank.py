"""Arrange a real `res.partner.bank` record for the least-privilege scenario (odoo leg only).

The seed has no bank accounts, so writing a hard-coded id yields MissingError before Odoo's
access check. The integration user cannot create one, so (like data/seed_odoo.py) we run a tiny
admin script through `odoo shell` in the container. Idempotent: the record is found by
acc_number before creating. Test-only; never imported by production code.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
ACC_NUMBER = "HL-TEST-LEAST-PRIVILEGE"
ODOO_CONF = "/tmp/odoo.conf"  # noqa: S108 - written by the container entrypoint
COMPOSE: tuple[str, ...] = (
    "docker",
    "compose",
    "--env-file",
    ".env",
    "-f",
    "infra/compose.dev.yml",
    "--profile",
    "erp",
)
SCRIPT = f"""
Bank = env['res.partner.bank']
rec = Bank.search([('acc_number', '=', {ACC_NUMBER!r})], limit=1)
if not rec:
    partner = env['res.partner'].search([('x_seed_ref', '!=', False)], limit=1)
    assert partner, 'no seeded partner to own the test bank account'
    rec = Bank.create({{'acc_number': {ACC_NUMBER!r}, 'partner_id': partner.id}})
    env.cr.commit()
print('HL_BANK_ID=%d' % rec.id)
"""
_MARKER = re.compile(r"^HL_BANK_ID=(\d+)$", re.MULTILINE)

Run = Callable[..., Any]


def parse_bank_id(stdout: str) -> int:
    m = _MARKER.search(stdout)
    if m is None:
        raise AssertionError("odoo shell did not report HL_BANK_ID")
    return int(m.group(1))


def shell_argv(db: str, compose: Sequence[str] = COMPOSE) -> list[str]:
    return [*compose, "exec", "-T", "odoo", "odoo", "shell", "-c", ODOO_CONF, "-d", db, "--no-http"]


def ensure_partner_bank(db: str, *, run: Run = subprocess.run) -> int:
    """Id of a real res.partner.bank (created on first use, reused afterwards)."""
    proc = run(
        shell_argv(db),
        check=True,
        input=SCRIPT,
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    return parse_bank_id(str(proc.stdout))
