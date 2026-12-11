import json
import logging
from datetime import datetime

import pytest
import structlog

from common.logging import configure_logging, get_logger


@pytest.fixture(autouse=True)
def reset() -> None:
    structlog.reset_defaults()


def emit(capsys: pytest.CaptureFixture[str], level: str = "INFO") -> dict[str, object]:
    configure_logging(level)
    get_logger("harborline.test").info("hello", ticket_id="T-1")
    out = capsys.readouterr().out.strip().splitlines()
    assert out, "no log line on stdout"
    return json.loads(out[-1])


def test_json_keys(capsys: pytest.CaptureFixture[str]) -> None:
    rec = emit(capsys)
    assert rec["event"] == "hello"
    assert rec["level"] == "info"
    assert rec["logger"] == "harborline.test"
    assert "timestamp" in rec


def test_extra_fields_kept(capsys: pytest.CaptureFixture[str]) -> None:
    assert emit(capsys)["ticket_id"] == "T-1"


def test_timestamp_iso_utc(capsys: pytest.CaptureFixture[str]) -> None:
    ts = str(emit(capsys)["timestamp"])
    assert ts.endswith(("Z", "+00:00"))
    parsed = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    assert parsed.utcoffset() is not None
    assert parsed.utcoffset().total_seconds() == 0  # pyright: ignore[reportOptionalMemberAccess]


def test_level_filters(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("WARNING")
    log = get_logger("x")
    log.info("quiet")
    log.warning("loud")
    lines = [json.loads(x) for x in capsys.readouterr().out.strip().splitlines()]
    assert [r["event"] for r in lines] == ["loud"]


def test_each_line_is_json(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("DEBUG")
    log = get_logger("x")
    log.debug("a")
    log.error("b")
    for line in capsys.readouterr().out.strip().splitlines():
        json.loads(line)


def test_stdlib_level_name_valid() -> None:
    assert logging.getLevelName("INFO") == logging.INFO
