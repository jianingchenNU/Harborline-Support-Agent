"""Owner rule 2026-12-21: tests isolate by their own ids and addresses; none deletes dev rows.

The reply rate limit counts committed rows per recipient over 24 hours, and the SLA cron test
commits holding replies. A test that asserts a send therefore uses an address of its own
(`fakes.contacts.fresh_address`, `fakes.own_address`, `fakes.m61_env.own_sender`), never the shared
Anna / Peter addresses. Static: no integration test asserts a recipient equal to a shared address
or hands one to a sender / address argument of a send.
"""

from __future__ import annotations

import re
from pathlib import Path

from fakes.llm_api import REPO

SHARED = r"(?:\bANNA\b|anna\.berg@nordhavn\.example|peter\.holm@nordhavn\.example)"
# a recipient asserted to be a shared address
RECIPIENT = re.compile(rf"(?:\.to\b|to_addrs?\b|outbound\.sent)[^\n]*{SHARED}")
# a shared address handed to a test's own mail or request
GIVEN = re.compile(rf"(?:address|sender)\s*=\s*{SHARED}")
SENDS = re.compile(
    r"outbound\.(?:sent|to\()|sent_mail\(|reply_outbound\(|any_outbound\(|holding_reply"
)


def sources() -> list[Path]:
    me = Path(__file__).name
    return sorted(p for p in (REPO / "tests" / "integration").glob("test_*.py") if p.name != me)


def test_no_integration_test_asserts_a_recipient_equal_to_a_shared_address() -> None:
    found = [
        f"{p.name}:{n}"
        for p in sources()
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), start=1)
        if RECIPIENT.search(line) and not line.lstrip().startswith("#")
    ]
    assert found == [], f"use the test's own address: {found}"


def test_no_integration_test_that_asserts_a_send_gives_a_shared_address_to_a_sender() -> None:
    found = [
        f"{p.name}:{n}"
        for p in sources()
        if SENDS.search(p.read_text(encoding="utf-8"))
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), start=1)
        if GIVEN.search(line)
    ]
    assert found == [], f"use fresh_address(): {found}"


def test_the_sla_holding_reply_test_uses_per_test_addresses() -> None:
    text = (REPO / "tests" / "integration" / "test_m56_sla_cron_pg.py").read_text(encoding="utf-8")
    assert "anna.berg@" not in text
    assert "peter.holm@" not in text
    assert "fresh_address" in text
