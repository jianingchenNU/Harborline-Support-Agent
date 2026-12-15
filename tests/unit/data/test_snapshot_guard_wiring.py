"""Text-level wiring of the snapshot guard into scripts/odoo_dump.sh and the Makefile."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
DUMP = (ROOT / "scripts" / "odoo_dump.sh").read_text(encoding="utf-8")
MAKEFILE = (ROOT / "Makefile").read_text(encoding="utf-8")


def _recipe(target: str) -> str:
    """Body (recipe lines) of a Makefile target, '' when absent."""
    m = re.search(rf"^{re.escape(target)}:[^\n]*\n((?:\t[^\n]*\n?|\n(?=\t))*)", MAKEFILE, re.M)
    return m.group(0) if m else ""


def test_dump_script_checks_guard_before_pg_dump() -> None:
    assert "snapshot_guard.py check" in DUMP
    assert "pg_dump" in DUMP
    assert DUMP.index("snapshot_guard.py check") < DUMP.index("pg_dump")


def test_dump_script_fails_hard_on_guard_failure() -> None:
    assert re.search(r"^set -[a-z]*e", DUMP, re.M)
    guard_line = next(ln for ln in DUMP.splitlines() if "snapshot_guard.py check" in ln)
    assert "|| true" not in guard_line
    assert not guard_line.lstrip().startswith("#")


def test_makefile_has_dump_target_running_the_script() -> None:
    body = _recipe("dump")
    assert body, "Makefile needs a `dump:` target"
    assert "scripts/odoo_dump.sh" in body
    assert re.search(r"^\.PHONY:.*\bdump\b", MAKEFILE, re.M)


def test_seed_marks_after_seeding_and_before_the_dump() -> None:
    body = _recipe("seed")
    assert "snapshot_guard.py mark" in body
    assert "seed_odoo.py" in body
    mark = body.index("snapshot_guard.py mark")
    assert body.index("seed_odoo.py") < mark
    dump = [i for i in (body.find("$(MAKE) dump"), body.find("odoo_dump.sh")) if i >= 0]
    assert dump, "seed must still produce the snapshot"
    assert mark < min(dump)


def test_fixture_seeding_and_test_odoo_clear_the_marker_first() -> None:
    fixtures = _recipe("seed-fixtures")
    assert "snapshot_guard.py clear" in fixtures
    assert fixtures.index("snapshot_guard.py clear") < fixtures.index("seed_odoo.py")
    test_odoo = _recipe("test-odoo")
    assert "snapshot_guard.py clear" in test_odoo
    # either directly before pytest, or via the seed-fixtures prerequisite
    header = test_odoo.splitlines()[0]
    assert "seed-fixtures" in header or test_odoo.index(
        "snapshot_guard.py clear"
    ) < test_odoo.index("pytest")


def test_reset_odoo_does_not_clear_the_marker() -> None:
    reset = _recipe("reset-odoo")
    assert "odoo_reset.sh" in reset
    assert "snapshot_guard" not in reset
    assert "snapshot_guard" not in (ROOT / "scripts" / "odoo_reset.sh").read_text(encoding="utf-8")


def test_reset_upgrades_the_addon_after_restoring_the_snapshot() -> None:
    """A snapshot made with an older harborline_trade must not be tested as-is: after the
    restore, reset-odoo upgrades the addon and restarts Odoo before re-issuing the key."""
    script = (ROOT / "scripts" / "odoo_reset.sh").read_text(encoding="utf-8")
    restore = script.index("pg_restore")
    upgrade = script.index("-u harborline_trade")
    restart = script.index("restart odoo", upgrade)
    key = script.index("odoo_bootstrap.py --key-only")
    assert restore < upgrade < restart < key
    assert "--stop-after-init" in script[upgrade - 200 : upgrade + 200]
