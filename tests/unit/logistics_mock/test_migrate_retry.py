"""logistics_mock.migrate: retry only while the database is unreachable, fail fast otherwise.

API: is_retryable(exc) -> bool; run(upgrade, *, attempts=30, delay=2.0, sleep, log) -> int;
main(argv=None) -> int (alembic upgrade head). Hermetic: no database."""

from __future__ import annotations

import importlib
import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any

import asyncpg.exceptions as pgx
import pytest
from alembic.util.exc import CommandError
from sqlalchemy.exc import OperationalError

REPO = Path(__file__).resolve().parents[3]
DOCKERFILE = REPO / "services" / "logistics-mock" / "Dockerfile"


def _migrate() -> Any:
    return importlib.import_module("logistics_mock.migrate")


class _Orig(Exception):
    """DBAPI-style error exposing sqlstate / pgcode, like SQLAlchemy's asyncpg adapter."""

    def __init__(self, sqlstate: str) -> None:
        super().__init__(f"sqlstate {sqlstate}")
        self.sqlstate = sqlstate
        self.pgcode = sqlstate


def _wrapped(orig: BaseException) -> OperationalError:
    err = OperationalError("connect", None, orig)
    err.__cause__ = orig
    return err


def _chained(outer: BaseException, inner: BaseException) -> BaseException:
    outer.__cause__ = inner
    return outer


def _context_chained(outer: BaseException, inner: BaseException) -> BaseException:
    outer.__context__ = inner
    return outer


RETRYABLE: list[Callable[[], BaseException]] = [
    lambda: ConnectionRefusedError(111, "Connection refused"),
    lambda: socket.gaierror(-2, "Name or service not known"),
    lambda: TimeoutError("timed out"),
    lambda: _chained(RuntimeError("wrapper"), ConnectionRefusedError(111, "refused")),
    lambda: _context_chained(RuntimeError("wrapper"), socket.gaierror(-2, "no such host")),
    lambda: _wrapped(_Orig("57P03")),
    lambda: _wrapped(_Orig("57P01")),
    lambda: _wrapped(_Orig("57P02")),
    lambda: _wrapped(pgx.CannotConnectNowError("the database system is starting up")),
    lambda: _wrapped(ConnectionRefusedError(111, "refused")),
    lambda: _chained(
        OperationalError("connect", None, RuntimeError("x")),
        pgx.CannotConnectNowError("the database system is starting up"),
    ),
]

NOT_RETRYABLE: list[Callable[[], BaseException]] = [
    lambda: _wrapped(pgx.InvalidPasswordError("password authentication failed")),
    lambda: _wrapped(_Orig("28P01")),
    lambda: _wrapped(_Orig("28000")),
    lambda: _wrapped(_Orig("3D000")),
    lambda: _wrapped(pgx.InvalidCatalogNameError('database "nope" does not exist')),
    lambda: _wrapped(_Orig("53300")),
    lambda: CommandError("Can't locate revision identified by 'abc'"),
    lambda: KeyError("missing"),
    lambda: _wrapped(_Orig("42601")),
    lambda: ValueError("bad migration"),
]


@pytest.mark.parametrize("make", RETRYABLE)
def test_retryable_errors(make: Callable[[], BaseException]) -> None:
    assert _migrate().is_retryable(make()) is True


@pytest.mark.parametrize("make", NOT_RETRYABLE)
def test_non_retryable_errors(make: Callable[[], BaseException]) -> None:
    assert _migrate().is_retryable(make()) is False


class _Recorder:
    def __init__(self, outcomes: list[BaseException | None]) -> None:
        self.outcomes = outcomes
        self.calls = 0
        self.sleeps: list[float] = []
        self.logs: list[str] = []

    def upgrade(self) -> None:
        outcome = self.outcomes[min(self.calls, len(self.outcomes) - 1)]
        self.calls += 1
        if outcome is not None:
            raise outcome


def _run(rec: _Recorder, **kw: Any) -> int:
    return _migrate().run(rec.upgrade, sleep=rec.sleeps.append, log=rec.logs.append, **kw)


def test_success_first_try() -> None:
    rec = _Recorder([None])
    assert _run(rec) == 0
    assert rec.calls == 1
    assert rec.sleeps == []


def test_retry_then_success() -> None:
    rec = _Recorder(
        [
            ConnectionRefusedError(111, "Connection refused"),
            socket.gaierror(-2, "Name or service not known"),
            _wrapped(pgx.CannotConnectNowError("the database system is starting up")),
            None,
        ]
    )
    assert _run(rec) == 0
    assert rec.calls == 4
    assert rec.sleeps == [2.0, 2.0, 2.0]
    assert len(rec.logs) == 3
    assert all("database not ready" in line and "retry" in line for line in rec.logs)
    assert "1/30" in rec.logs[0]
    assert all("Traceback" not in line for line in rec.logs)


@pytest.mark.parametrize("make", NOT_RETRYABLE)
def test_non_retryable_fails_immediately_with_real_message(
    make: Callable[[], BaseException],
) -> None:
    exc = make()
    rec = _Recorder([exc])
    assert _run(rec) == 1
    assert rec.calls == 1
    assert rec.sleeps == []
    assert len(rec.logs) == 1
    line = rec.logs[0]
    assert "migration failed" in line
    assert type(exc).__name__ in line
    assert str(exc) in line
    assert "Traceback" not in line


def test_non_retryable_after_retries_stops() -> None:
    rec = _Recorder(
        [ConnectionRefusedError(111, "refused"), _wrapped(pgx.InvalidPasswordError("bad pw"))]
    )
    assert _run(rec) == 1
    assert rec.calls == 2
    assert rec.sleeps == [2.0]
    assert "bad pw" in rec.logs[-1]


def test_exhausted_attempts() -> None:
    rec = _Recorder([ConnectionRefusedError(111, "Connection refused")])
    assert _run(rec, attempts=5) == 1
    assert rec.calls == 5
    assert len(rec.sleeps) <= 5
    assert all(s == 2.0 for s in rec.sleeps)
    last = rec.logs[-1]
    assert "gave up" in last
    assert "5 attempts" in last
    assert "Connection refused" in last
    assert all("Traceback" not in line for line in rec.logs)


def test_default_attempts_is_30() -> None:
    rec = _Recorder([TimeoutError("timed out")])
    assert _run(rec) == 1
    assert rec.calls == 30


def test_main_returns_zero_when_upgrade_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    import alembic.command

    calls: list[object] = []
    monkeypatch.setattr(alembic.command, "upgrade", lambda *a, **k: calls.append(a))
    monkeypatch.setenv("ALEMBIC_CONFIG", str(REPO / "services" / "logistics-mock" / "alembic.ini"))
    assert _migrate().main([]) == 0
    assert len(calls) == 1


def test_main_returns_one_on_non_retryable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import alembic.command

    def boom(*_a: object, **_k: object) -> None:
        raise CommandError("Can't locate revision")

    monkeypatch.setattr(alembic.command, "upgrade", boom)
    monkeypatch.setenv("ALEMBIC_CONFIG", str(REPO / "services" / "logistics-mock" / "alembic.ini"))
    assert _migrate().main([]) == 1
    err = capsys.readouterr().err
    assert "Can't locate revision" in err
    assert "Traceback" not in err


def test_dockerfile_cmd_uses_migrate_module() -> None:
    text = DOCKERFILE.read_text()
    assert "python -m logistics_mock.migrate" in text
    assert "until alembic upgrade head" not in text
    cmd = next(ln for ln in text.splitlines() if ln.startswith("CMD"))
    assert "python -m logistics_mock.migrate" in cmd
    assert "&&" in cmd
    assert cmd.index("&&") < cmd.index("exec uvicorn")
    assert cmd.index("python -m logistics_mock.migrate") < cmd.index("&&")
