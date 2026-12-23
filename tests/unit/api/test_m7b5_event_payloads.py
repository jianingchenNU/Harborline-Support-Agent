"""M7.B5: the keys the audit trail shows are those rest-api.md names, minus the withheld ones."""

from __future__ import annotations

import re
from pathlib import Path

from api.console.events import SHOWN_KEYS, shown_payload

REPO = Path(__file__).resolve().parents[3]
REST = REPO / "specs" / "001-support-agent" / "contracts" / "rest-api.md"
WITHHELD = {"raw_sha256", "sha256", "against", "jti", "jtis"}


def documented() -> dict[str, str]:
    """Event type -> the cells of its table rows (one event can be in two tables)."""
    found: dict[str, str] = {}
    for line in REST.read_text(encoding="utf-8").splitlines():
        row = re.match(r"\| `([a-z_]+\.[a-z_]+)`[^|]*\|(.*)", line)
        if row:
            found[row[1]] = found.get(row[1], "") + row[2]
    return found


def test_every_event_of_the_tables_is_known_and_no_other() -> None:
    assert set(documented()) == set(SHOWN_KEYS)


def test_every_shown_key_is_named_in_the_row_of_its_event() -> None:
    rows = documented()
    for type_, keys in SHOWN_KEYS.items():
        missing = [k for k in keys if f"`{k}`" not in rows[type_]]
        assert not missing, (type_, missing)
        assert not WITHHELD & set(keys)


def test_an_event_type_the_code_writes_is_in_the_table() -> None:
    written = re.compile(
        r"(?:EVENT\w*|[A-Z_]+|type) = \"((?:ticket|message|approval|draft|reply|sop|risk_gate"
        r"|action|agent|sender)\.[a-z_]+)\"|\(\"(attachment\.[a-z_]+)\""
    )
    found: set[str] = set()
    for folder in ("packages", "apps/api", "apps/worker"):
        for path in (REPO / folder).rglob("*.py"):
            for match in written.finditer(path.read_text(encoding="utf-8")):
                found.add(match[1] or match[2])
    assert len(found) > 30
    assert found <= set(SHOWN_KEYS)


def test_an_unknown_event_type_and_an_unknown_key_are_not_shown() -> None:
    assert shown_payload("ticket.something_new", {"message_id": "x"}) == {}
    stored = {"message_id": "x", "raw_sha256": "y", "threaded_by": "references", "new": 1}
    assert shown_payload("message.received", stored) == {
        "message_id": "x",
        "threaded_by": "references",
    }
