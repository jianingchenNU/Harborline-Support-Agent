"""The model check of a person's text through the worker (M8.1, owner change a, 2026-12-24).

In live mode only the worker can call a model. The API puts the text and its facts under a random
id into Valkey, queues `check_reply_text` with the id alone (arq logs a job's arguments) and waits
a short time for the answer. Both entries expire; nothing is stored in the database. No answer in
time is "not checked". Sending a reply never waits for this.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Sequence
from typing import Any, Protocol, cast
from uuid import UUID, uuid4

from agent.drafting.facts import Fact, from_json, to_json
from agent.drafting.guard_model import GuardUnavailable, ReplyGuard
from agent.llm.metered import calls_for_ticket

JOB = "check_reply_text"
ASKED_TTL_S = 60
ANSWER_TTL_S = 60


class Store(Protocol):
    """What is used of the Valkey client (the arq pool is one)."""

    def set(self, name: str, value: str, *, ex: int) -> Awaitable[Any]: ...
    def getdel(self, name: str) -> Awaitable[Any]: ...
    def rpush(self, name: str, *values: str) -> Awaitable[int]: ...
    def expire(self, name: str, time: int) -> Awaitable[bool]: ...
    def blpop(self, keys: list[str], timeout: float) -> Awaitable[Any]: ...
    def enqueue_job(self, function: str, *args: Any, **kwargs: Any) -> Awaitable[object]: ...


def _asked(check_id: str) -> str:
    return f"reply-check:{check_id}"


def _answer(check_id: str) -> str:
    return f"reply-check:{check_id}:answer"


def job_guard(store: Any, *, wait_s: float) -> ReplyGuard:
    """A `ReplyGuard` that asks the worker. `store()` gives the Valkey client."""

    async def guard(
        body_text: str, *, ticket_id: UUID, message_id: UUID, facts: Sequence[Fact] = ()
    ) -> list[dict[str, str]]:
        del message_id
        client = cast(Store, await store())
        check_id = str(uuid4())
        asked = {"ticket_id": str(ticket_id), "text": body_text, "facts": to_json(facts)}
        await client.set(_asked(check_id), json.dumps(asked), ex=ASKED_TTL_S)
        await client.enqueue_job(JOB, check_id, _expires=wait_s)
        found = await client.blpop([_answer(check_id)], timeout=wait_s)
        answer: Any = None if found is None else json.loads(found[1])
        if not isinstance(answer, list):
            raise GuardUnavailable("no answer from the worker")
        return cast(list[dict[str, str]], answer)

    return guard


async def answer_check(store: Any, check_id: str, guard: ReplyGuard) -> str:
    """The worker's side: "unknown" (too late, or done already), "checked" or "unavailable"."""
    client = cast(Store, store)
    raw = await client.getdel(_asked(check_id))
    if raw is None:
        return "unknown"
    asked: dict[str, Any] = json.loads(raw)
    ticket_id = UUID(asked["ticket_id"])
    try:
        with calls_for_ticket(str(ticket_id)):
            found: list[dict[str, str]] | None = await guard(
                asked["text"],
                ticket_id=ticket_id,
                message_id=ticket_id,
                facts=from_json(asked["facts"]),
            )
    except GuardUnavailable:
        found = None
    await client.rpush(_answer(check_id), json.dumps(found))
    await client.expire(_answer(check_id), ANSWER_TTL_S)
    return "unavailable" if found is None else "checked"


__all__ = ["JOB", "answer_check", "job_guard"]
