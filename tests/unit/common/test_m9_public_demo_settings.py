"""M9.1: what the public demo refuses to start with (rest-api.md "Public demo").

Interfaces: `Settings.public_demo_state: Path | None` (env HARBORLINE_PUBLIC_DEMO_STATE, blank is
unset), `Settings.public_demo: bool`, `Settings.anthropic_key_present: str` (env
HARBORLINE_ANTHROPIC_KEY_PRESENT). The API and the worker both build `Settings`, so a refusal
there stops both.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from common import public_demo
from common.config import Settings

DB_PASSWORD = "pw-marker-9f3a"
KEY = "sk-ant-marker-51c7"
PRESENT = "marker-present-77"
STATE = "/nonexistent/public-demo-state.json"
DATABASE = f"postgresql+asyncpg://u:{DB_PASSWORD}@h:5432/harborline_demo"

ALLOWED = {
    "DATABASE_URL": DATABASE,
    "VALKEY_URL": "redis://h:6379/1",
    "MODEL_MODE": "replay",
    "ERP_ADAPTER": "fake",
    "RUNTIME_LIVE_MODELS": "false",
    "HARBORLINE_FIXED_NOW": "2026-12-14T09:00:00+00:00",
    "HARBORLINE_PUBLIC_DEMO_STATE": STATE,
}
UNSET = (
    "ANTHROPIC_API_KEY",
    "HARBORLINE_ANTHROPIC_KEY_PRESENT",
    "HARBORLINE_CLOCK_OFFSET_SECONDS",
    "RUNTIME_LEDGER_PATH",
)


def settings(monkeypatch: pytest.MonkeyPatch, **change: str | None) -> Settings:
    """The demo stack's configuration with some variables changed (None: unset)."""
    for name in UNSET:
        monkeypatch.delenv(name, raising=False)
    for name, value in {**ALLOWED, **change}.items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    return Settings(_env_file=None)  # pyright: ignore[reportCallIssue]


def test_the_demo_configuration_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    built = settings(monkeypatch)
    assert built.public_demo is True
    assert built.public_demo_state == Path(STATE)
    assert built.anthropic_key_present == ""
    blank_key = settings(monkeypatch, HARBORLINE_ANTHROPIC_KEY_PRESENT="", ANTHROPIC_API_KEY="")
    assert blank_key.public_demo is True


@pytest.mark.parametrize("raw", [None, "", "  "], ids=["unset", "blank", "spaces"])
def test_without_a_state_file_the_demo_is_off_and_nothing_is_refused(
    monkeypatch: pytest.MonkeyPatch, raw: str | None
) -> None:
    built = settings(
        monkeypatch,
        HARBORLINE_PUBLIC_DEMO_STATE=raw,
        ANTHROPIC_API_KEY=KEY,
        HARBORLINE_ANTHROPIC_KEY_PRESENT="yes",
    )
    assert built.public_demo is False
    assert built.public_demo_state is None


# A fixed clock is already refused with other models or another ERP, so those cases leave it out:
# the refusal they see is the public demo's own.
REFUSED: dict[str, dict[str, str | None]] = {
    "live models allowed": {"RUNTIME_LIVE_MODELS": "true"},
    "live model mode": {
        "MODEL_MODE": "live",
        "RUNTIME_LIVE_MODELS": "true",
        "RUNTIME_LEDGER_PATH": "/nonexistent/ledger.jsonl",
        "HARBORLINE_FIXED_NOW": None,
    },
    "models unavailable": {"MODEL_MODE": "unavailable", "HARBORLINE_FIXED_NOW": None},
    "real erp": {"ERP_ADAPTER": "odoo", "HARBORLINE_FIXED_NOW": None},
    "another database": {"DATABASE_URL": DATABASE.replace("harborline_demo", "harborline")},
    "no fixed clock": {"HARBORLINE_FIXED_NOW": None},
    "running clock": {
        "HARBORLINE_FIXED_NOW": None,
        "HARBORLINE_CLOCK_OFFSET_SECONDS": "60",
        "MODEL_MODE": "live",
    },
    "anthropic key set": {"ANTHROPIC_API_KEY": KEY},
    "key reported present": {"HARBORLINE_ANTHROPIC_KEY_PRESENT": PRESENT},
}


@pytest.mark.parametrize("change", list(REFUSED.values()), ids=list(REFUSED))
def test_the_public_demo_refuses_to_start_and_shows_no_value(
    monkeypatch: pytest.MonkeyPatch, change: dict[str, str | None]
) -> None:
    with pytest.raises(ValidationError) as caught:
        settings(monkeypatch, **change)
    shown = str(caught.value) + repr(caught.value)
    for value in (DB_PASSWORD, KEY, PRESENT, STATE):
        assert value not in shown


def test_the_demo_closes_when_its_reset_is_long_overdue() -> None:
    """Security review 2026-12-25: a dead reset must not leave what visitors wrote in public."""
    due = datetime(2026, 12, 25, 13, tzinfo=UTC)
    state = public_demo.DemoState(state=public_demo.UP, epoch="e", next_reset_at=due)
    assert public_demo.is_up(state, due + timedelta(minutes=9))
    assert not public_demo.is_up(state, due + timedelta(minutes=10))
    assert not public_demo.is_up(None, due)
