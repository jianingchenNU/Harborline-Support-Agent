"""The hourly reset of the public demo (M9.1): `python -m worker.public_reset`, its own container.

One reset: the services stop (common.public_demo), everything a visitor left behind goes (the queue,
the test mailbox, the stored mails, the database), the database comes back from its template, the
services start, and the four demo mails are posted through the webhook like any other mail. A step
that fails is logged by name and the whole reset is tried again a minute later; until one succeeds
the demo stays closed.

The only container with the database superuser: it has no port and reads nothing a visitor wrote.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

import httpx
import psycopg
from pydantic import AwareDatetime, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from redis.asyncio import Redis

from common.clock import DEMO_DATABASE
from common.demo_database import MAINTENANCE_DATABASE, reset
from common.logging import configure_logging, get_logger
from common.public_demo import RESETTING, UP, DemoState, refuses_to_start, write_state
from common.storage import S3ObjectStore
from common.time import utcnow
from common.webhook import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign

INTERVAL = timedelta(hours=1)
RETRY_S = 60.0
STOP_WAIT_S = 40.0
START_WAIT_S = 180.0

_log = get_logger(__name__)


class ResetSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", hide_input_in_errors=True)

    admin_database_url: SecretStr
    valkey_url: SecretStr
    s3_endpoint_url: str
    s3_bucket: str
    s3_access_key: SecretStr
    s3_secret_key: SecretStr
    s3_region: str = "us-east-1"
    email_webhook_secret: SecretStr
    mailpit_url: str = "http://mailpit:8025"
    api_url: str = "http://api:8000"
    ready_urls: str = "http://api:8000/readyz http://commerce-mcp:8080/healthz"
    mails_dir: Path = Path("/srv/harborline/mails")
    fixed_now: AwareDatetime = Field(validation_alias="HARBORLINE_FIXED_NOW")
    state_file: Path = Field(validation_alias="HARBORLINE_PUBLIC_DEMO_STATE")


class AdminDatabase:
    """The superuser, one statement per connection (`common.demo_database.Executor`)."""

    def __init__(self, url: str) -> None:
        self._url = url

    def _connect(self, database: str) -> psycopg.Connection[Any]:
        return psycopg.connect(self._url, dbname=database, autocommit=True)

    def run(self, database: str, sql: str) -> None:
        with self._connect(database) as conn:
            conn.execute(sql)  # pyright: ignore[reportArgumentType, reportCallIssue]

    def scalar(self, database: str, sql: str) -> str | None:
        with self._connect(database) as conn:
            row = conn.execute(sql).fetchone()  # pyright: ignore[reportArgumentType, reportCallIssue]
        return None if row is None or row[0] is None else str(row[0])


class Stack(Protocol):
    async def wait_until_stopped(self) -> None: ...
    async def clear(self) -> None: ...
    async def recreate_database(self) -> None: ...
    async def wait_until_started(self) -> None: ...
    async def post_mails(self) -> None: ...


async def reset_once(
    stack: Stack, state_file: Path, *, now: Callable[[], datetime] = utcnow
) -> DemoState:
    """One reset; returns the state that visitors see after it."""
    begin = now()
    epoch = begin.strftime("%Y%m%dT%H%M%SZ")
    state = DemoState(state=RESETTING, epoch=epoch, next_reset_at=begin + INTERVAL)
    write_state(state_file, state)
    await stack.wait_until_stopped()
    await stack.clear()
    await stack.recreate_database()
    state = DemoState(state=UP, epoch=epoch, next_reset_at=begin + INTERVAL)
    write_state(state_file, state)
    await stack.wait_until_started()
    await stack.post_mails()
    return state


async def _until(what: str, limit_s: float, done: Callable[[], Awaitable[bool]]) -> bool:
    end = time.monotonic() + limit_s
    while time.monotonic() < end:
        if await done():
            return True
        await asyncio.sleep(1.0)
    _log.warning("public_reset.waited_too_long", what=what)
    return False


class ComposeStack:
    """The containers of infra/compose.prod.yml."""

    def __init__(self, settings: ResetSettings) -> None:
        self._s = settings
        self._db = AdminDatabase(settings.admin_database_url.get_secret_value())

    async def wait_until_stopped(self) -> None:
        sql = f"SELECT count(*) FROM pg_stat_activity WHERE datname = '{DEMO_DATABASE}'"  # noqa: S608

        async def quiet() -> bool:
            return await asyncio.to_thread(self._db.scalar, MAINTENANCE_DATABASE, sql) == "0"

        await _until("open connections", STOP_WAIT_S, quiet)  # the DROP below ends what is left

    async def clear(self) -> None:
        queue = Redis.from_url(self._s.valkey_url.get_secret_value())  # pyright: ignore[reportUnknownMemberType]
        try:
            await queue.flushdb()  # pyright: ignore[reportUnknownMemberType]
        finally:
            await queue.aclose()
        store = S3ObjectStore(
            bucket=self._s.s3_bucket,
            endpoint_url=self._s.s3_endpoint_url,
            region=self._s.s3_region,
            access_key=self._s.s3_access_key.get_secret_value(),
            secret_key=self._s.s3_secret_key.get_secret_value(),
        )
        await store.clear()
        async with httpx.AsyncClient(timeout=30) as http:
            answer = await http.delete(f"{self._s.mailpit_url}/api/v1/messages")
            answer.raise_for_status()

    async def recreate_database(self) -> None:
        await asyncio.to_thread(reset, self._db)

    async def wait_until_started(self) -> None:
        async def ready() -> bool:
            try:
                async with httpx.AsyncClient(timeout=5) as http:
                    answers = [await http.get(url) for url in self._s.ready_urls.split()]
            except httpx.HTTPError:
                return False
            return all(a.status_code == 200 for a in answers)

        if not await _until("services", START_WAIT_S, ready):
            raise RuntimeError("the services did not start")

    async def post_mails(self) -> None:
        secret = self._s.email_webhook_secret.get_secret_value()
        stamp = str(int(self._s.fixed_now.timestamp()))
        async with httpx.AsyncClient(timeout=30) as http:
            for mail in self.mails():
                raw = mail.read_bytes()
                answer = await http.post(
                    f"{self._s.api_url}/v1/inbound/email/generic",
                    content=raw,
                    headers={
                        "Content-Type": "message/rfc822",
                        TIMESTAMP_HEADER: stamp,
                        SIGNATURE_HEADER: sign(secret, stamp, raw),
                    },
                )
                answer.raise_for_status()

    def mails(self) -> Sequence[Path]:
        found = sorted(self._s.mails_dir.glob("*.eml"))
        if not found:
            raise RuntimeError("there are no demo mails")
        return found


def _close(state_file: Path) -> None:
    """After a failed reset nobody works on half a demo. When even this fails (a full disk), the
    services close by themselves (`common.public_demo.OVERDUE`)."""
    state = DemoState(state=RESETTING, epoch="failed", next_reset_at=utcnow())
    try:
        write_state(state_file, state)
    except OSError as err:
        _log.error("public_reset.state_not_written", error_type=type(err).__name__)


async def run(settings: ResetSettings) -> None:
    stack = ComposeStack(settings)
    while True:
        try:
            state = await reset_once(stack, settings.state_file)
        except Exception as err:  # the text may hold a connection string
            _log.error("public_reset.failed", error_type=type(err).__name__)
            _close(settings.state_file)
            await asyncio.sleep(RETRY_S)
            continue
        _log.info("public_reset.done", epoch=state.epoch)
        await asyncio.sleep(max(0.0, (state.next_reset_at - datetime.now(UTC)).total_seconds()))


def main() -> int:
    if refuses_to_start():
        return 1
    configure_logging("INFO")
    asyncio.run(run(ResetSettings()))  # pyright: ignore[reportCallIssue]
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
