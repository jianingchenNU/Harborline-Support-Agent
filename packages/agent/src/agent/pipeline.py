"""The worker's inbound pipeline: one graph run per stored message, inside the job's transaction."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from agent.deps import GraphDeps, run_config
from agent.graph import build_graph
from agent.state import TicketState
from common.tickets.models import Message


@dataclass(frozen=True)
class RunResult:
    ticket_id: str
    message_id: str
    path: list[str]  # node names in the order they ran
    language: str | None
    review_reason: str | None
    # Identity of the sender of THIS message (`guards.sender.SenderIdentity` as a dict); None
    # when identify_sender did not run (automatic mail).
    sender: dict[str, Any] | None
    flags: list[str]  # per-run flags, e.g. `unverified_sender`


Pipeline = Callable[[AsyncSession, Message], Awaitable[RunResult]]


def build_pipeline(deps: GraphDeps) -> Pipeline:
    graph = build_graph()

    async def pipeline(session: AsyncSession, message: Message) -> RunResult:
        initial: TicketState = {
            "ticket_id": str(message.ticket_id),
            "message_id": str(message.id),
            "path": [],
            "flags": [],
        }
        final: dict[str, Any] = await graph.ainvoke(initial, config=run_config(session, deps))
        return RunResult(
            ticket_id=initial["ticket_id"],
            message_id=initial["message_id"],
            path=list(final.get("path", [])),
            language=final.get("language"),
            review_reason=final.get("review_reason"),
            sender=final.get("sender"),
            flags=list(final.get("flags", [])),
        )

    return pipeline


__all__ = ["GraphDeps", "Pipeline", "RunResult", "build_pipeline"]
