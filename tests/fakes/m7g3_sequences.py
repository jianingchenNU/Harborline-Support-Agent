# ruff: noqa: S311 - a seeded generator, so that a sequence can be run again
"""M7 gate round 3: seeded sequences of mails and actions on one ticket, through the real graph,
API and release job, and the invariant checked after every step.

THE INVARIANT: every inbound message whose reply was not sent leaves its ticket in at least one
queue or with an assignee, except exactly

(a) the review exit of owner ruling 13: the message's only need is the move into review it made
    itself for a model reason, nothing was drafted, and the ticket left review by that exit since;
(b) a person released the reply to a newer message while this one only had a held reply, never
    released (M8.9);
(c) a person discarded this message's reply and released another one afterwards.

Also: at most one mail row per draft and one mail per row. And a ticket in review on which nothing
is open for anybody but the newest held reply can be ended by releasing it, PROVIDED the ticket's
buyer sent no message after the answered one. When he did, the owner's approved rule applies (plan
§3.1 item 5: "No newer buyer message may exist, else 409 newer_message"), answered or not: a known
limit, a question to the owner in M8.9. That case is checked too: the release answers 409
`newer_message` and the ticket is in the review queue or has an assignee."""

from __future__ import annotations

import random
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent.drafting.models import HANDOFF_REASONS
from common.errors import Unavailable
from fakes.eml import build_eml
from fakes.fake_chat_model import FakeResponse
from fakes.m7b6_env import (
    ReleaseWorker,
    age_replies,
    answer,
    discard,
    query,
    refused,
    release,
    shown_held,
    ticket_of,
)
from fakes.m54b_env import SigningKeys, User
from fakes.m54c_env import World, typed_error
from fakes.m61_env import draft_payload, paragraph, script_drafts
from fakes.m63_env import Died
from fakes.sop_env import FINISH, SopScriptModel, call, classification_for

QUEUES = ("review", "specialist", "awaiting_approval", "escalated")
# from the rules, not from the product
MODEL_REASONS = {"low_confidence", "classification_schema_error", "model_unavailable"}
RELEASABLE = {"autonomy_review", "decline_review", "reply_rate_limited"}
BLOCKING_FLAGS = {
    "sanctions_hit",
    "bec_suspected",
    "escalation_signal",
    "human_requested",
    "injection_suspected",
}

PLAIN_MAILS = [
    "clean_l0",
    "clean_l1",
    "question_l0",
    "question_l1",
    "model_outage",
    "erp_outage",
    "lookup_outage",
    "unverified",
    "human",
    "legal",
    *[f"handoff_{reason}" for reason in HANDOFF_REASONS],
]
CLAIM_MAILS = ["claim_l0", "claim_l1"]
MAILS = [*PLAIN_MAILS, *CLAIM_MAILS]
APPROVAL_ACTIONS = ["approve", "blocked", "reject", "expiry"]
DRAFT_ACTIONS = ["release", "release_refused", "release_crash", "release_cut", "discard"]
# M7 gate round 4: the person releases, the job runs later (at any later step) or never
DRAFT_ACTIONS += ["release_unrun", "late_job"]
ACTIONS = [*APPROVAL_ACTIONS, *DRAFT_ACTIONS, "takeover"]
# the send policy's limit per address: a matter of time, not of who needs a person
RATE_LIMITED = {"code": "not_releasable", "reason": "reply_rate_limited"}
# how often a step is drawn among those possible (default 1): a sequence that only discards and
# hands off seldom gets to a sent reply
WEIGHTS = {"clean_l0": 4, "clean_l1": 4, "question_l0": 2, "question_l1": 2, "release": 5}
WEIGHTS |= {"release_refused": 2, "release_crash": 2, "release_cut": 2, "approve": 3}
WEIGHTS |= {"release_unrun": 3, "late_job": 4}


@dataclass(frozen=True)
class Violation:
    kind: str  # "forgotten" | "two_mails" | "not_finishable" | "crash"
    after: str  # the step after which it was seen
    detail: str

    def __str__(self) -> str:
        return f"{self.kind} after {self.after}: {self.detail}"


def _order_model(classification: FakeResponse | None = None, *, ask: bool = False) -> Any:
    return SopScriptModel(
        responses=[],
        classification=classification or classification_for("order_status"),
        script=[FINISH] if ask else [call("get_order", ref="NH-4471"), FINISH],
        extract_facts={},
    )


class Run:
    def __init__(self, world: World) -> None:
        self.world = world
        self.root: str | None = None
        self.tickets: list[uuid.UUID] = []
        self.inbound: list[uuid.UUID] = []
        self.outbounds: list[Any] = []
        self.claimed = False
        self.unrun: list[uuid.UUID] = []  # released drafts whose job has not run
        self.holders = 0
        self.levels = {"claim": "L0", "order": "L0"}
        self.people: dict[str, User] = {}
        self.seen: dict[str, bool] = {}  # which exceptions were used, whether the end released

    @property
    def ticket(self) -> uuid.UUID:
        return self.tickets[-1]

    async def person(self, role: str = "specialist") -> User:
        if role not in self.people:
            self.people[role] = await self.world.api.user([role])
        return self.people[role]

    async def worker(self, model: Any = None) -> Any:
        self.holders += 1
        worker = await self.world.worker(f"S{self.holders}", model=model)
        self.outbounds.append(worker.deps.outbound)
        return worker

    def set_level(self, kind: str, level: str) -> None:
        self.levels[kind] = level
        levels = dict(self.levels)
        self.world.autonomy_for = lambda intent: levels[
            "claim" if intent == "shortage_wrong_item" else "order"
        ]

    # --- reading ---------------------------------------------------------------------------------
    async def pending(self) -> list[uuid.UUID]:
        sql = (
            "SELECT r.id FROM app.approval_requests r JOIN app.approval_status s ON s.id = r.id"
            " WHERE r.ticket_id = ANY(:t) AND s.status = 'awaiting_approval'"
            " ORDER BY r.requested_at, r.id"
        )
        return [r["id"] for r in await query(self.world.api, sql, t=self.tickets)]

    async def held(self) -> tuple[uuid.UUID, dict[str, Any]] | None:
        who = await self.person()
        for ticket in reversed(self.tickets):
            found = await shown_held(self.world.api, who, ticket)
            if found is not None:
                return ticket, found
        return None

    async def applicable(self) -> list[str]:
        if not self.tickets:
            return list(MAILS)
        steps = [s for s in MAILS if not (self.claimed and s in CLAIM_MAILS)]
        if await self.pending():
            steps += APPROVAL_ACTIONS
        held = await self.held()
        if held is not None:
            _, shown = held
            if shown["release_blocked_by"] is None:
                steps += ["release", "release_refused", "release_crash", "release_cut"]
                steps.append("release_unrun")
            if shown["can_discard"]:
                steps.append("discard")
        if self.unrun:
            steps.append("late_job")
        row = await ticket_of(self.world.api, self.ticket)
        if row["assignee_id"] is None and row["status"] not in ("closed", "resolved", "new"):
            steps.append("takeover")
        return steps

    # --- the steps -------------------------------------------------------------------------------
    async def step(self, name: str) -> None:
        if name in MAILS:
            await self._mail(name)
        elif name in APPROVAL_ACTIONS:
            await self._decide(name)
        elif name == "takeover":
            row = await ticket_of(self.world.api, self.ticket)
            # an escalated ticket is compliance's to take
            escalated = row["status"] == "escalated"
            who = await (self.person("compliance") if escalated else self.person())
            response = await self.world.api.takeover(who, self.ticket)
            assert response.status_code == 200, response.text
            await self._drain()
        elif name == "late_job":
            job = ReleaseWorker(self.world.api)
            self.outbounds.append(job.outbound)
            await job.run(self.unrun.pop(0))
        else:
            await self._draft(name)

    def _delivered(self, ids: dict[str, Any]) -> None:
        ticket = uuid.UUID(ids["ticket_id"])
        if ticket not in self.tickets:
            self.tickets.append(ticket)
            self.world.tickets.append(ticket)
        message = uuid.UUID(ids["message_id"])
        self.inbound.append(message)
        self.world.messages.append(message)
        if self.root is None:
            self.root = ids.get("rfc_message_id")

    async def _mail(self, name: str) -> None:
        world = self.world
        self.set_level(
            "claim" if name in CLAIM_MAILS else "order", "L1" if name.endswith("_l1") else "L0"
        )
        model: Any
        if name in CLAIM_MAILS:
            self.claimed = True
            ids, model = await world.claim_mail("1150.00", in_reply_to=self.root)
            self._delivered(ids)
        elif name == "unverified":
            model = _order_model()
            rfc = f"<{uuid.uuid4().hex}@elsewhere.example>"
            raw = build_eml(
                message_id=rfc,
                sender=f"x.{uuid.uuid4().hex[:8]}@elsewhere.example",
                in_reply_to=self.root,
                references=self.root,
                body="Hello,\n\nWhere is our order with PO NH-4471?\n",
            )
            ids = await world.durable.deliver_raw(raw)
            self._delivered({**ids, "rfc_message_id": rfc})
        else:
            body: dict[str, Any] = {}
            if name.startswith("question"):
                body = {"body": "Hello,\n\nWhere is our order?\n"}
            if name == "human":
                body = {"body": "HUMAN\n"}
            classification = None
            if name == "model_outage":
                classification = FakeResponse(error="unavailable")
            if name == "legal":
                classification = classification_for("legal_or_chargeback")
            model = _order_model(classification, ask=name.startswith("question"))
            if name.startswith("handoff_"):
                text = "Your order is in production. A colleague will follow up with you."
                reason = name.removeprefix("handoff_")
                script_drafts(
                    model,
                    draft_payload([paragraph("order_status", text)], handoff=reason),
                )
            ids = await world.durable.deliver_mail(in_reply_to=self.root, **body)
            self._delivered(ids)
        worker = await self.worker(model)
        if name == "lookup_outage":
            worker.deps.contacts.error = Unavailable("the contact lookup is down")
        if name == "erp_outage":
            error = typed_error("Unavailable", None, retryable=True)
            for tool in ("get_order", "get_buyer_profile", "list_orders"):
                world.mcp.canned[tool] = [error] * 20
        try:
            outcome = await worker.inbound(ids["message_id"])
        finally:
            world.mcp.canned.clear()
        assert outcome in ("processed", "parked"), f"the inbound job returned {outcome!r}"
        if outcome == "parked":
            await world.the_request(ids["message_id"])

    async def _drain(self) -> None:
        pending = list(self.world.resumes.resumes)
        self.world.resumes.resumes.clear()
        for approval_id in pending:
            worker = await self.worker()
            await worker.resume(approval_id)

    async def _decide(self, name: str) -> None:
        approval = (await self.pending())[0]
        if approval not in self.world.approvals:
            self.world.approvals.append(approval)
        if name == "blocked":
            self.world.mcp.reject_claim()
        decision = "reject" if name == "reject" else "approve"
        sam = await self.world.person("sam")
        api = self.world.api
        if name == "reject":
            response = await api.decide(sam, approval, decision, comment="no")
        else:
            response = await api.decide(sam, approval, decision)
        # 409: the ticket is no longer the agent's (escalated, taken, flagged); nothing changes
        assert response.status_code in (200, 409), response.text
        if name == "expiry":
            self.world.mcp.clock.advance(3 * 24 * 3600)
        try:
            await self._drain()
        finally:
            if name == "expiry":
                self.world.mcp.clock.advance(-3 * 24 * 3600)

    async def _draft(self, name: str) -> None:
        held = await self.held()
        assert held is not None
        ticket, shown = held
        draft = uuid.UUID(shown["draft_id"])
        who = await self.person()
        api = self.world.api
        if name == "discard":
            response = await discard(api, who, ticket, draft)
            assert response.status_code == 200, response.text
            return
        response = await release(api, who, ticket, draft)
        assert response.status_code == 200, response.text
        if name == "release_unrun":
            self.unrun.append(draft)
            return
        job = ReleaseWorker(api)
        self.outbounds.append(job.outbound)
        if name == "release_refused":
            job.outbound.error = RuntimeError("the mail server refuses")
        if name == "release_crash":
            job.outbound.die_after = True
        if name == "release_cut":
            job.outbound.die_before = True
        try:
            await job.run(draft)
        except Died:
            if name == "release_crash":  # arq runs it again; the cut-off one is never run
                job.later()
                await job.run(draft)

    # --- the invariant ---------------------------------------------------------------------------
    async def _in_a_queue(self, ticket: uuid.UUID) -> bool:
        row = await ticket_of(self.world.api, ticket)
        if row["assignee_id"] is not None:
            return True
        who = await self.person()
        for queue in QUEUES:
            path = f"/v1/tickets?queue={queue}&cursor={row['ticket_no'] + 1}"
            response = await self.world.api.call(who, "GET", path)
            assert response.status_code == 200, response.text
            if str(ticket) in [i["id"] for i in response.json()["items"]]:
                return True
        return False

    async def _facts(self) -> Facts:
        api, ids = self.world.api, self.tickets
        messages = await query(
            api,
            "SELECT id, ticket_id, received_at FROM app.messages"
            " WHERE ticket_id = ANY(:t) AND direction = 'inbound'",
            t=ids,
        )
        drafts = await query(
            api,
            "SELECT id, message_id, status FROM app.reply_drafts WHERE ticket_id = ANY(:t)"
            " ORDER BY created_at, version, id",
            t=ids,
        )
        mails = await query(
            api,
            "SELECT draft_id, message_id, status FROM app.outbound_messages"
            " WHERE ticket_id = ANY(:t) AND kind = 'reply'",
            t=ids,
        )
        events = await query(
            api,
            "SELECT id, ticket_id, type, payload FROM app.ticket_events"
            " WHERE ticket_id = ANY(:t) ORDER BY id",
            t=ids,
        )
        decisions = await query(
            api,
            "SELECT draft_id, decision, at FROM app.reply_decisions WHERE ticket_id = ANY(:t)",
            t=ids,
        )
        return Facts(self.inbound, messages, drafts, mails, events, decisions)

    async def check(self, after: str) -> Violation | None:
        facts = await self._facts()
        with_row = [m["draft_id"] for m in facts.mails]
        twice = [d for d, n in Counter(with_row).items() if n > 1]
        mails = sum(len(o.sent) for o in self.outbounds)
        if twice or mails > len(with_row):
            return Violation("two_mails", after, f"{twice} {mails} mails, {len(with_row)} rows")
        queued: dict[uuid.UUID, bool] = {}
        for message in facts.messages:
            mid, ticket = message["id"], message["ticket_id"]
            if facts.answered(mid):
                continue
            if ticket not in queued:
                queued[ticket] = await self._in_a_queue(ticket)
            if queued[ticket]:
                continue
            excused = facts.exception(mid, ticket)
            if excused is not None:
                self.seen[excused] = True
                continue
            row = await ticket_of(self.world.api, ticket)
            number = self.inbound.index(mid) + 1
            needs = facts.needs(mid, ticket)
            return Violation(
                "forgotten",
                after,
                f"message {number} unanswered, records {needs}, drafts "
                f"{[d['status'] for d in facts.drafts_of(mid)]}; ticket {row['status']} "
                f"{row['status_reason']} flags {row['flags']}, in no queue",
            )
        return None

    async def _only_the_held_reply_is_open(
        self,
    ) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, str | None, dict[str, Any]] | None:
        """(ticket, draft, its message, ticket reason, held_reply) of a ticket in review on which
        nothing is open for anybody but that reply, else None."""
        held = await self.held()
        if held is None or await self.pending():
            return None
        ticket, shown = held
        draft = uuid.UUID(shown["draft_id"])
        row = await ticket_of(self.world.api, ticket)
        if row["status"] != "human_review" or row["assignee_id"] is not None:
            return None
        if BLOCKING_FLAGS & set(row["flags"]):
            return None
        facts = await self._facts()
        (mine,) = [d["message_id"] for d in facts.drafts if d["id"] == draft]
        others = [m["id"] for m in facts.messages if m["id"] != mine]
        if any(not facts.answered(m) for m in others):
            return None
        if set(facts.needs(mine, ticket)) - RELEASABLE:
            return None
        return ticket, draft, mine, row["status_reason"], shown

    def _not_finishable(
        self, after: str, message: uuid.UUID, reason: str | None, blocked: Any
    ) -> Violation:
        number = self.inbound.index(message) + 1
        return Violation(
            "not_finishable",
            after,
            f"message {number} holds the only open reply, ticket reason {reason}: {blocked}",
        )

    async def _buyer_wrote_later(self, ticket: uuid.UUID, message: uuid.UUID) -> bool:
        """The ticket's buyer (a verified sender of it) wrote after the answered message."""
        sql = (
            "SELECT m.id FROM app.messages m JOIN app.tickets t ON t.id = m.ticket_id"
            " WHERE t.id = :t AND m.direction = 'inbound' AND m.sender_verified"
            " AND m.buyer_id = t.buyer_id"
        )
        theirs = {r["id"] for r in await query(self.world.api, sql, t=ticket)}
        return any(m in theirs for m in self.inbound[self.inbound.index(message) + 1 :])

    async def _blocked_by_the_later_message(
        self, after: str, ticket: uuid.UUID, draft: uuid.UUID, message: uuid.UUID
    ) -> Violation | None:
        """The excluded case (M8.9): refused as `newer_message`, and still with a person."""
        self.seen["later_buyer_message_blocks"] = True
        response = await release(self.world.api, await self.person(), ticket, draft)
        if answer(response) == refused("newer_message") and await self._with_a_person(ticket):
            return None
        return Violation(
            "newer_message_rule",
            after,
            f"message {self.inbound.index(message) + 1}, a later buyer message: the release "
            f"answered {answer(response)}, or the ticket is in no review queue",
        )

    async def _with_a_person(self, ticket: uuid.UUID) -> bool:
        row = await ticket_of(self.world.api, ticket)
        if row["assignee_id"] is not None:
            return True
        path = f"/v1/tickets?queue=review&cursor={row['ticket_no'] + 1}"
        response = await self.world.api.call(await self.person(), "GET", path)
        assert response.status_code == 200, response.text
        return str(ticket) in [i["id"] for i in response.json()["items"]]

    async def check_releasable(self, after: str) -> Violation | None:
        """Changes nothing: such a reply is offered for release, or refused for the later buyer
        message."""
        found = await self._only_the_held_reply_is_open()
        if found is None:
            return None
        self.seen["only_the_held_reply_open"] = True
        ticket, draft, mine, reason, shown = found
        if await self._buyer_wrote_later(ticket, mine):
            return await self._blocked_by_the_later_message(after, ticket, draft, mine)
        blocked = shown["release_blocked_by"]
        if blocked is None or blocked == RATE_LIMITED:  # over in a day: proved at the end
            return None
        return self._not_finishable(after, mine, reason, shown["release_blocked_by"])

    async def check_finishable(self) -> Violation | None:
        """At the end of a sequence (it changes the ticket): releasing that reply ends it."""
        found = await self._only_the_held_reply_is_open()
        if found is None:
            return None
        ticket, draft, mine, reason, shown = found
        if await self._buyer_wrote_later(ticket, mine):
            return None  # checked after the last step
        self.seen["released_at_the_end"] = True
        if shown["release_blocked_by"] == RATE_LIMITED:  # a day passes
            self.seen["rate_limit_waited_out"] = True
            sql = "SELECT id FROM app.outbound_messages WHERE ticket_id = ANY(:t)"
            rows = await query(self.world.api, sql, t=self.tickets)
            await age_replies(self.world.api, [r["id"] for r in rows])
        response = await release(self.world.api, await self.person(), ticket, draft)
        if response.status_code != 200:
            return self._not_finishable("the end", mine, reason, response.json())
        job = ReleaseWorker(self.world.api)
        outcome = await job.run(draft)
        after = await ticket_of(self.world.api, ticket)
        if outcome == "sent" and after["status"] in ("resolved", "awaiting_customer"):
            return None
        state = f"job {outcome}, ticket {after['status']} {after['status_reason']}"
        return self._not_finishable("the end", mine, reason, state)


@dataclass
class Facts:
    order: list[uuid.UUID]
    messages: list[dict[str, Any]]
    drafts: list[dict[str, Any]]
    mails: list[dict[str, Any]]
    events: list[dict[str, Any]]
    decisions: list[dict[str, Any]]

    def drafts_of(self, message: uuid.UUID) -> list[dict[str, Any]]:
        return [d for d in self.drafts if d["message_id"] == message]

    def answered(self, message: uuid.UUID) -> bool:
        return any(m["message_id"] == message and m["status"] == "sent" for m in self.mails)

    def needs(self, message: uuid.UUID, ticket: uuid.UUID) -> list[str]:
        """The reasons on record for this message, `lost` for a failed or uncertain reply."""
        drafts = {str(d["id"]) for d in self.drafts_of(message)}
        found: list[str] = []
        for e in self.events:
            payload = e["payload"]
            if e["ticket_id"] != ticket:
                continue
            if payload.get("message_id") == str(message) and (
                e["type"] == "ticket.review_requested"
                or (e["type"] == "ticket.status_changed" and payload.get("to") == "human_review")
            ):
                found.append(str(payload.get("reason")))
            lost = e["type"] in ("reply.failed", "message.reply_uncertain")
            if lost and payload.get("draft_id") in drafts:
                found.append("lost")
        if any(m["message_id"] == message and m["status"] == "sending" for m in self.mails):
            found.append("lost")
        return found

    def exception(self, message: uuid.UUID, ticket: uuid.UUID) -> str | None:
        """Which of the three exceptions holds for this unanswered message, if any."""
        if self._review_exit(message, ticket):
            return "review_exit"
        if self._newer_released(message, ticket):
            return "newer_released"
        if self._discarded_then_released(message):
            return "discarded_then_released"
        return None

    def _review_exit(self, message: uuid.UUID, ticket: uuid.UUID) -> bool:
        if self.drafts_of(message):
            return False
        mine = [
            e
            for e in self.events
            if e["ticket_id"] == ticket and e["payload"].get("message_id") == str(message)
        ]
        if any(e["type"] == "ticket.review_requested" for e in mine):
            return False
        entries = [
            e
            for e in mine
            if e["type"] == "ticket.status_changed" and e["payload"]["to"] == "human_review"
        ]
        if not entries or entries[-1]["payload"]["reason"] not in MODEL_REASONS:
            return False
        return any(
            e["ticket_id"] == ticket
            and e["id"] > entries[-1]["id"]
            and e["type"] == "ticket.status_changed"
            and (e["payload"]["from"], e["payload"]["to"]) == ("human_review", "triaged")
            for e in self.events
        )

    def _released_and_sent(self) -> list[tuple[uuid.UUID, Any]]:
        """(message, time of the decision) of every released reply that went out."""
        owner = {d["id"]: d["message_id"] for d in self.drafts}
        sent = {m["draft_id"] for m in self.mails if m["status"] == "sent"}
        return [
            (owner[d["draft_id"]], d["at"])
            for d in self.decisions
            if d["decision"] == "release" and d["draft_id"] in sent
        ]

    def _newer_released(self, message: uuid.UUID, ticket: uuid.UUID) -> bool:
        drafts = self.drafts_of(message)
        if not drafts or drafts[-1]["status"] not in ("held", "approved"):
            return False
        if set(self.needs(message, ticket)) - RELEASABLE:
            return False
        if any(
            d["draft_id"] == drafts[-1]["id"] and d["decision"] == "release" for d in self.decisions
        ):
            return False  # a released reply that was not sent is more than a held one (round 4)
        holds = [
            e["payload"]["reason"]
            for e in self.events
            if e["type"] == "draft.held" and e["payload"]["draft_id"] == str(drafts[-1]["id"])
        ]
        if not holds or holds[-1] not in RELEASABLE:
            return False
        position = self.order.index(message)
        return any(self.order.index(m) > position for m, _ in self._released_and_sent())

    def _discarded_then_released(self, message: uuid.UUID) -> bool:
        drafts = self.drafts_of(message)
        if not drafts or drafts[-1]["status"] != "discarded":
            return False
        discarded = [
            d["at"]
            for d in self.decisions
            if d["draft_id"] == drafts[-1]["id"] and d["decision"] == "discard"
        ]
        if not discarded:
            return False
        return any(m != message and at > max(discarded) for m, at in self._released_and_sent())


Choose = Callable[[Run, int], Awaitable[str | None]]


def seeded(seed: int) -> Choose:
    """2 to 4 inbound messages, with actions between and after them."""
    rng = random.Random(seed)
    mails = rng.randint(2, 4)
    trailing = rng.randint(0, 3)

    def draw(steps: list[str]) -> str:
        return rng.choices(steps, weights=[WEIGHTS.get(s, 1) for s in steps])[0]

    async def choose(run: Run, done: int) -> str | None:
        nonlocal trailing
        possible = await run.applicable()
        actions = [s for s in possible if s in ACTIONS]
        if "takeover" in actions and rng.random() > 0.15:
            actions.remove("takeover")  # it satisfies the invariant for good
        sent = len(run.inbound)
        if sent >= mails:
            if not actions or trailing <= 0:
                return None
            trailing -= 1
            return draw(actions)
        if actions and rng.random() < 0.5:
            return draw(actions)
        return draw([s for s in possible if s in MAILS])

    return choose


def scripted(steps: Sequence[str]) -> Choose:
    """The given steps; one that is not possible at its turn is left out."""
    left = list(steps)

    async def choose(run: Run, done: int) -> str | None:
        while left:
            name = left.pop(0)
            if name in await run.applicable():
                return name
        return None

    return choose


@dataclass
class Outcome:
    steps: list[str]
    violation: Violation | None
    seen: tuple[str, ...] = ()


async def play(tmp_path: Path, keys: SigningKeys, choose: Choose) -> Outcome:
    folder = tmp_path / uuid.uuid4().hex[:8]
    folder.mkdir()
    world = await World.open(folder, keys, autonomy_for=lambda _i: "L0")
    steps: list[str] = []
    try:
        run = Run(world)
        while (name := await choose(run, len(steps))) is not None:
            steps.append(name)
            try:
                await run.step(name)
            except Exception as error:  # a step that blows up is a finding, with its sequence
                return Outcome(steps, Violation("crash", name, repr(error)[:600]))
            found = await run.check(name) or await run.check_releasable(name)
            if found is not None:
                return Outcome(steps, found)
        end = await run.check_finishable()
        return Outcome(steps, end, tuple(sorted(run.seen)))
    finally:
        await world.close()


async def shortest(tmp_path: Path, keys: SigningKeys, found: Outcome) -> Outcome:
    """Leave out one step after another while the same kind of violation stays."""
    best = found
    index = 0
    while index < len(best.steps):
        steps = best.steps[:index] + best.steps[index + 1 :]
        again = await play(tmp_path, keys, scripted(steps))
        if again.violation and best.violation and again.violation.kind == best.violation.kind:
            best, index = again, 0
        else:
            index += 1
    return best
