"""The place an SOP eval case runs: the dev Postgres inside ONE outer transaction that is rolled
back at close, the real webhook app in-process (an in-memory object store, an enqueuer that only
records), and a fixed clock.

Like the integration tests' environment: sessions join the outer transaction with
`join_transaction_mode="create_savepoint"`, so every commit of the code under test only releases
a savepoint and nothing of a case survives `close()`. Needs `make up` and `make migrate`; the
database URL comes from the settings (`DATABASE_URL`), never from this module.
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
)

from common.config import Settings, get_settings
from common.db import create_engine
from common.storage import InMemoryObjectStore, ObjectStore

# The clock of every case: the dates in the case files (deliveries, claim windows) count from it.
FIXED_NOW = datetime(2026, 12, 16, 12, 0, 0, tzinfo=UTC)
ENDPOINT = "/v1/inbound/email/generic"
AUTHSERV_ID = "mx.harborline.example"  # the authserv-id the cases' Authentication-Results use
STORE_BUCKET = "sop-eval"


class Intake(Protocol):
    """What `evals.sop.runner.run_case` needs of an environment (the integration tests'
    `IntakeEnv` has the same surface)."""

    factory: async_sessionmaker[AsyncSession]
    store: Any
    now: datetime

    async def deliver(self, raw: bytes) -> Any: ...


class RecordingEnqueuer:
    def __init__(self) -> None:
        self.enqueued: list[UUID] = []

    async def enqueue_inbound(self, message_id: UUID) -> None:
        self.enqueued.append(message_id)

    async def enqueue_resume(self, approval_id: UUID) -> None:
        """The eval decides no approval; a resume would be recorded like a message."""
        self.enqueued.append(approval_id)

    async def enqueue_release(self, draft_id: UUID) -> None:
        """The eval releases no reply either (M7.B6)."""
        self.enqueued.append(draft_id)

    async def enqueue_suggestion(self, request_id: UUID) -> None:
        """No person asks for a draft in the eval (M8.0b)."""
        self.enqueued.append(request_id)

    async def check_sender(self, message_id: UUID, user_id: UUID) -> list[str] | None:
        """Nor for a new check of a sender (M8.9)."""
        return None


class EvalIntake:
    """`await EvalIntake.open()`, then `close()` (rolls everything back)."""

    def __init__(
        self,
        engine: AsyncEngine,
        conn: AsyncConnection,
        trans: Any,
        factory: async_sessionmaker[AsyncSession],
        store: ObjectStore,
        app: Any,
        secret: str,
    ) -> None:
        self.engine, self.conn, self._trans = engine, conn, trans
        self.factory = factory
        self.store = store
        self.app = app
        self.secret = secret
        self.now = FIXED_NOW

    @classmethod
    async def open(cls, settings: Settings | None = None) -> EvalIntake:
        from api.app import create_app

        cfg = settings if settings is not None else get_settings()
        engine = create_engine(cfg.database_url.get_secret_value())
        conn = await engine.connect()
        trans = await conn.begin()
        try:
            factory = async_sessionmaker(
                bind=conn, expire_on_commit=False, join_transaction_mode="create_savepoint"
            )
            store = InMemoryObjectStore(STORE_BUCKET)
            secret = secrets.token_hex(24)  # this process only: signs the eval's own requests
            app_settings = Settings(  # pyright: ignore[reportCallIssue]
                _env_file=None,  # pyright: ignore[reportCallIssue]
                database_url="postgresql+asyncpg://unused@localhost/unused",  # pyright: ignore[reportArgumentType]
                valkey_url="redis://localhost:6379/1",  # pyright: ignore[reportArgumentType]
                email_webhook_secret=secret,  # pyright: ignore[reportArgumentType]
                s3_bucket=STORE_BUCKET,
            )
            env = cls(engine, conn, trans, factory, store, None, secret)
            env.app = create_app(
                app_settings,
                checks={},
                session_factory=factory,
                object_store=store,
                enqueuer=RecordingEnqueuer(),
                clock=lambda: env.now,
            )
        except BaseException:
            await trans.rollback()
            await conn.close()
            await engine.dispose()
            raise
        return env

    async def close(self) -> None:
        try:
            await self._trans.rollback()
        finally:
            await self.conn.close()
            await self.engine.dispose()

    async def deliver(self, raw: bytes) -> Any:
        """POST `raw` to the webhook, signed as the provider signs it."""
        from api.inbound import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign

        timestamp = str(int(self.now.timestamp()))
        headers = {
            "Content-Type": "message/rfc822",
            TIMESTAMP_HEADER: timestamp,
            SIGNATURE_HEADER: sign(self.secret, timestamp, raw),
        }
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://eval"
        ) as client:
            return await client.post(ENDPOINT, content=raw, headers=headers)


__all__ = ["AUTHSERV_ID", "FIXED_NOW", "EvalIntake", "Intake"]
