"""arq worker definition. Run with `python -m worker`.

The inbound job runs `agent.pipeline` (the intake part of the ticket graph, M3.2) for one stored
message. Models come from `build_runtime_router` (`MODEL_MODE`): none by default, replay of
committed cassettes (`CASSETTE_DIR`; a missing directory stops the worker at start-up), or
ledger-metered live models only with RUNTIME_LIVE_MODELS=true and RUNTIME_LEDGER_PATH (M5.0b).
Until M6.3 binds the send adapter the outbound port refuses to send. The sender's contact is
looked up through commerce-mcp (`MCP_URL`, `MCP_SERVICE_TOKEN`); without them the lookup
is `Unavailable` and the message goes to a human. The same HTTP caller is given to the graph
as `GraphDeps.mcp_call_tool` for `agent.tools.mcp_caller` (the only builder of `_meta`); nothing
calls a tool through it before M5."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, ClassVar
from uuid import UUID

from arq.connections import RedisSettings
from arq.constants import result_key_prefix
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent.contacts import McpContactLookup
from agent.deps import GraphDeps
from agent.llm.router import build_runtime_router
from agent.outbound import RefusingOutboundMail
from agent.pipeline import build_pipeline
from agent.tools.mcp_http import McpHttpToolCaller
from common.config import get_settings
from common.db import create_engine, make_session_factory
from common.storage import S3ObjectStore
from common.tickets.models import Message
from common.time import calendar_from_settings, utcnow

INBOUND_JOB_PREFIX = "inbound:"  # api.inbound.inbound_job_id

# The pipeline's return value (agent.pipeline.RunResult) is not used by the job.
Pipeline = Callable[[AsyncSession, Message], Awaitable[object]]


def build_redis_settings() -> RedisSettings:
    return RedisSettings.from_dsn(get_settings().valkey_url.get_secret_value())


async def ping(ctx: dict[str, Any]) -> str:
    """Smoke-test job: proves enqueue → run → result through Valkey."""
    return "pong"


async def process_inbound_message(ctx: dict[str, Any], message_id: str) -> str:
    """Run the inbound pipeline for one stored message, at most once per message.

    The message row is locked for the whole run; `processed_at` is set in the same transaction
    as the pipeline's writes, so a failure leaves the message unprocessed and a redundant run
    (arq forgets a finished job id after a while) is a no-op.
    """
    session_factory: Callable[[], AsyncSession] = ctx["session_factory"]
    pipeline: Pipeline = ctx["pipeline"]
    async with session_factory() as session:
        try:
            message = (
                await session.execute(
                    select(Message).where(Message.id == UUID(message_id)).with_for_update()
                )
            ).scalar_one_or_none()
            if message is None:
                await session.rollback()
                return "unknown"
            if message.processed_at is not None:
                await session.rollback()
                return "already_processed"
            await pipeline(session, message)
            message.processed_at = utcnow()
            await session.commit()
        except BaseException:
            await session.rollback()
            raise
    return "processed"


async def on_startup(ctx: dict[str, Any]) -> None:
    settings = get_settings()
    engine = create_engine(settings.database_url.get_secret_value())
    ctx["engine"] = engine
    ctx["session_factory"] = make_session_factory(engine)
    mcp_call_tool = McpHttpToolCaller(settings.mcp_url, settings.mcp_service_token)
    ctx["pipeline"] = build_pipeline(
        GraphDeps(
            object_store=S3ObjectStore.from_settings(settings),
            models=build_runtime_router(settings, cassette_root=settings.cassette_dir),
            outbound=RefusingOutboundMail(),
            clock=utcnow,
            contacts=McpContactLookup(mcp_call_tool),
            authserv_id=settings.email_authserv_id,
            calendar=calendar_from_settings(settings),
            mcp_call_tool=mcp_call_tool,
        )
    )


async def on_shutdown(ctx: dict[str, Any]) -> None:
    engine = ctx.get("engine")
    if engine is not None:
        await engine.dispose()


async def forget_inbound_result(ctx: dict[str, Any]) -> None:
    """Drop the stored result of an inbound job right after it ended.

    arq refuses to enqueue a job id while its result exists (kept 1 h by default). Without this
    a redelivery of a message whose job FAILED would be answered 200 but queue nothing. The
    exactly-once guard is `messages.processed_at`, not the job id.
    """
    job_id = str(ctx.get("job_id", ""))
    if job_id.startswith(INBOUND_JOB_PREFIX):
        await ctx["redis"].delete(result_key_prefix + job_id)


class WorkerSettings:
    functions: ClassVar[list[Any]] = [ping, process_inbound_message]
    on_startup = on_startup
    on_shutdown = on_shutdown
    after_job_end = forget_inbound_result
    health_check_interval: ClassVar[int] = 30  # seconds; `python -m worker --check` reads it
    # redis_settings is injected at start-up (worker.__main__) so importing needs no config.
