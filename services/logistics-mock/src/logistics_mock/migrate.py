"""Container entrypoint step: `alembic upgrade head`, retrying only while Postgres is unreachable.

After a host reboot the Docker daemon restarts containers in arbitrary order (compose
`depends_on` is not applied), so the database may not resolve or accept connections yet.
Those errors are retried (bounded); every other migration error fails at once with its
real message, so a bad password or a broken revision does not hide behind a retry loop.

Run: python -m logistics_mock.migrate   (alembic config from $ALEMBIC_CONFIG or ./alembic.ini)
"""

from __future__ import annotations

import os
import socket
import sys
import time
from collections.abc import Callable, Iterator, Sequence

# 57P03 cannot_connect_now (starting up / shutting down / recovery),
# 57P01 admin_shutdown, 57P02 crash_shutdown. asyncpg exceptions carry `sqlstate` as a class
# attribute (CannotConnectNowError.sqlstate == "57P03"), so no asyncpg import (untyped) is needed.
RETRYABLE_SQLSTATES = frozenset({"57P03", "57P01", "57P02"})
# Network-level "not reachable yet" errors only: other OSErrors (a missing or unreadable file)
# are real failures and must not be retried.
CONNECTION_ERRORS: tuple[type[OSError], ...] = (ConnectionError, socket.gaierror, TimeoutError)


def _chain(exc: BaseException) -> Iterator[BaseException]:
    """The exception, its DBAPI `.orig`, `__cause__` and `__context__`, transitively; no cycles."""
    seen: set[int] = set()
    stack: list[BaseException] = [exc]
    while stack:
        cur = stack.pop()
        if id(cur) in seen:
            continue
        seen.add(id(cur))
        yield cur
        orig: object = getattr(cur, "orig", None)
        for nxt in (orig, cur.__cause__, cur.__context__):
            if isinstance(nxt, BaseException):
                stack.append(nxt)


def _sqlstate(exc: BaseException) -> str | None:
    for attr in ("sqlstate", "pgcode"):
        value: object = getattr(exc, attr, None)
        if isinstance(value, str) and value:
            return value
    return None


def is_retryable(exc: BaseException) -> bool:
    """True only if the error means "database not reachable yet".

    A server-reported SQLSTATE outside RETRYABLE_SQLSTATES anywhere in the chain (auth
    failure, unknown database, too many connections, SQL error, ...) wins over everything.
    """
    links = list(_chain(exc))
    states = [s for s in (_sqlstate(link) for link in links) if s is not None]
    if any(s not in RETRYABLE_SQLSTATES for s in states):
        return False
    if states:
        return True
    return any(isinstance(link, CONNECTION_ERRORS) for link in links)


def _one_line(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def _stderr(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


def run(
    upgrade: Callable[[], object],
    *,
    attempts: int = 30,
    delay: float = 2.0,
    sleep: Callable[[float], object] = time.sleep,
    log: Callable[[str], object] = _stderr,
) -> int:
    """Call `upgrade` until it succeeds (0), fails non-retryably (1) or attempts run out (1)."""
    for attempt in range(1, attempts + 1):
        try:
            upgrade()
        except Exception as exc:  # classified below; reported without traceback
            if not is_retryable(exc):
                log(f"migration failed: {_one_line(exc)}")
                return 1
            if attempt >= attempts:
                log(
                    f"migration gave up after {attempts} attempts: database not ready: "
                    f"{_one_line(exc)}"
                )
                return 1
            log(
                f"database not ready (attempt {attempt}/{attempts}): {_one_line(exc)}; "
                f"retry in {delay:g}s"
            )
            sleep(delay)
        else:
            return 0
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    del argv  # no options; kept for a uniform entrypoint signature
    from alembic import command
    from alembic.config import Config

    cfg = Config(os.environ.get("ALEMBIC_CONFIG", "alembic.ini"))
    return run(lambda: command.upgrade(cfg, "head"))


if __name__ == "__main__":
    raise SystemExit(main())
