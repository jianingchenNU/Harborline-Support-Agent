"""Test kit of M5.2 part 2a: one mail of any sender through the real webhook and the real worker
job with the SOP fakes of `fakes.sop_env` (recording commerce-mcp, `SopScriptModel`), and the
shared sender constants.

Everything runs on `IntakeEnv` (rolled-back dev Postgres, fake models, no network).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from common.errors import Unavailable
from common.tickets.models import Ticket
from fakes.contacts import ANNA, BUYER_A, OTHER_BUYER_CONTACT, FakeContactLookup
from fakes.intake_env import IntakeEnv
from fakes.m51c_env import BODY, deliver
from fakes.sop_env import (
    FINISH,
    RecordingMcp,
    SopRun,
    SopScriptModel,
    call,
    classification_for,
    run_sop_pipeline,
)

KYSTBO_AUTH = (
    "mx.harborline.example; spf=pass smtp.mailfrom=kystbo.example;"
    " dkim=pass header.d=kystbo.example",
)
EVIL_AUTH = (
    "mx.harborline.example; spf=pass smtp.mailfrom=evil.example; dkim=pass header.d=evil.example",
)
STRANGER = "mallory@evil.example"
ORDER_STATUS_SCRIPT: list[Any] = [call("get_order", ref="NH-4471"), FINISH]


class FlakyContacts(FakeContactLookup):
    """The contact lookup is `Unavailable` for its first `fail_times` calls (every call with
    `fail_times=None`), then answers like `FakeContactLookup`. `hook` is awaited at the start
    of every call (e.g. to probe the database for locks)."""

    def __init__(
        self,
        fail_times: int | None = None,
        *,
        hook: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        super().__init__()
        self.fail_times = fail_times
        self.hook = hook

    async def find_by_email(self, address: str) -> Any:
        if self.hook is not None:
            await self.hook()
        if self.fail_times is None or len(self.calls) < self.fail_times:
            self.calls.append(address)
            raise Unavailable("commerce-mcp is down")
        return await super().find_by_email(address)


async def run_mail(
    intake: IntakeEnv,
    mcp: RecordingMcp,
    *,
    mid: str,
    ticket: Ticket | None = None,
    sender: str = ANNA,
    auth_results: tuple[str, ...] | None = None,
    intent: str = "order_status",
    script: list[Any] | None = None,
    facts: dict[str, Any] | None = None,
    body: str = BODY,
    contacts: Any = None,
    sleep: Any = None,
    model: SopScriptModel | None = None,
    extra_headers: dict[str, str] | None = None,
    tool_schemas: Any = None,
    use_static_schemas: bool = True,
    router: Any = None,
    deps_extra: dict[str, Any] | None = None,
) -> SopRun:
    """Deliver one mail (a new ticket, or threaded onto `ticket` by its subject token), run the
    worker job over it and return what happened. The fake classifier labels it `intent` (0.93)
    and the gather model follows `script` (default: `get_order(NH-4471)`, then finish)."""
    ids = await deliver(
        intake,
        mid,
        ticket=ticket,
        sender=sender,
        auth_results=auth_results,
        body=body,
        extra_headers=extra_headers,
    )
    used = model or SopScriptModel(
        responses=[],
        classification=classification_for(intent),
        script=ORDER_STATUS_SCRIPT if script is None else script,
        extract_facts=facts or {},
    )
    result = await run_sop_pipeline(
        intake,
        ids["message_id"],
        model=used,
        mcp=mcp,
        contacts=contacts if contacts is not None else FakeContactLookup(),
        sleep=sleep,
        tool_schemas=tool_schemas,
        use_static_schemas=use_static_schemas,
        router=router,
        deps_extra=deps_extra,
    )
    return SopRun(
        ids=ids,
        result=result,
        model=used,
        mcp=mcp,
        ticket=await intake.ticket(ids["ticket_id"]),
        events=await intake.events_of(ids["ticket_id"]),
    )


async def refresh(intake: IntakeEnv, run: SopRun) -> SopRun:
    """The run with the ticket and events as they are now."""
    run.ticket = await intake.ticket(run.ids["ticket_id"])
    run.events = await intake.events_of(run.ids["ticket_id"])
    return run


__all__ = [
    "ANNA",
    "BUYER_A",
    "EVIL_AUTH",
    "KYSTBO_AUTH",
    "ORDER_STATUS_SCRIPT",
    "OTHER_BUYER_CONTACT",
    "STRANGER",
    "FlakyContacts",
    "refresh",
    "run_mail",
]
