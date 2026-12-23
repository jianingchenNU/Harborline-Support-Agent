"""The approval decision and the ticket takeover (m5b-plan §3.3, §3.4, §6.4).

One transaction per request. Lock order everywhere: the ticket row `FOR UPDATE` first, then the
request row(s) `FOR UPDATE`. Checks run in the plan's order and the first failure wins; a
refusal raises `ApiError` inside the transaction, so nothing is written. The resume job is
enqueued after the commit (`resume:<approval_id>`); an enqueue failure does not undo the decision.

Events carry ids, role keys, integers and policy versions only: never the comment text, a token
or a PAT (owner ruling 5: the user id on every decision event).
"""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, cast
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationError, field_validator
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from agent.drafting.checks import language_findings
from api.approvals import minting
from api.approvals.errors import ApiError
from api.approvals.keys import KEY_INVALIDATED, KeyState, key_state, key_to_give
from api.auth import AuthenticatedUser
from common.approvals.models import ApprovalDecision, ApprovalRequest, ReplyDraft, TicketTakeover
from common.lexicon import LANGUAGES, UNKNOWN_LANGUAGE, UNKNOWN_LANGUAGE_DETAIL
from common.logging import get_logger
from common.money import Money
from common.money_text import amounts_in_text, unreadable_amounts
from common.reply_numbers import (
    UNTRACED_NUMBER,
    ReplyEvidence,
    address_findings,
    bank_detail_findings,
    commitment_number_findings,
    in_scope_numbers,
    traced_date_findings,
)
from common.tickets import Ticket, TicketStatus, agent_actionable, append_event, set_status
from common.tickets.models import Message
from guards.output import (
    evidence_from,
    extract_percentages,
    internal_data_findings,
    pii_findings,
    unreadable_dates,
)
from policy import PolicyError, PolicyVerdict, evaluate
from policy.actions import payload_hash
from policy.facts import FACTS_BY_POLICY
from policy.gate import KEY_ROLES, GateAction, approvers_for

_log = get_logger(__name__)

AWAITING = "awaiting_approval"
MAX_REPLY_TEXT_CHARS = 20_000
REPLY_TEXT_REJECTED = "reply_text_rejected"
CHECK_FAILED = "check_failed"  # S4: a check that raised; the text is refused
# M6.2b change F: the advisory Haiku check of an approver's text
# (`await reply_guard(body_text, ticket_id=..., message_id=...) -> [{check, detail}]`)
ReplyGuard = Callable[..., Awaitable[list[dict[str, str]]]]
REPLY_GUARD_TIMEOUT_S = 30.0
GUARD_UNAVAILABLE = "guard_unavailable"
NO_DRAFT_LANGUAGE = "en"  # an approver's text for a message with no draft (`draft_language`)
DEFAULT_OWN_DOMAINS = frozenset({"harborline.example"})
MONEY_TOOLS = frozenset({"issue_credit_note", "issue_refund"})
TAKEOVER_ROLES = frozenset({"specialist", "supervisor", "finance", "compliance", "admin"})
ESCALATED_TAKEOVER_ROLES = frozenset({"compliance", "admin"})
TAKEOVER_TO_IN_PROGRESS = frozenset(
    {
        TicketStatus.TRIAGED,
        TicketStatus.REOPENED,
        TicketStatus.AWAITING_APPROVAL,
        TicketStatus.AWAITING_CUSTOMER,
        TicketStatus.HUMAN_REVIEW,
    }
)


# --- request body ------------------------------------------------------------------------------
class AmountIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount_minor: StrictInt
    currency: str


class EditedAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action_index: StrictInt
    amount: AmountIn


class DecisionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "edit", "reject", "takeover"]
    revision: StrictInt
    edited_action: EditedAction | None = None
    # M6.1 change F: the approver's text of the reply, checked by code (`reply_text_findings`)
    reply_text: str | None = Field(default=None, max_length=MAX_REPLY_TEXT_CHARS)
    comment: str = Field(default="", max_length=1000)  # approval_decisions CHECK (<= 1000)

    @field_validator("reply_text", "comment")
    @classmethod
    def _no_nul(cls, value: str | None) -> str | None:
        # a NUL character or a lone surrogate cannot be stored in a Postgres text column: refused
        # as 422, never a 500
        # (U9 crash input "\x00 5 cartons", which the narrowed number check no longer refuses)
        if value is not None and "\x00" in value:
            raise ValueError("the text contains a NUL character")
        if value is not None:  # nor a lone surrogate (UTF-8 cannot carry it)
            try:
                value.encode("utf-8")
            except UnicodeEncodeError:
                raise ValueError("the text contains a lone surrogate") from None
        return value


@dataclass
class Outcome:
    body: dict[str, Any]
    resume: list[UUID] = field(default_factory=list[UUID])


def _actor(user: AuthenticatedUser) -> str:
    return f"user:{user.user_id}"


# --- reads ------------------------------------------------------------------------------------
_REQUEST_TICKET = text("SELECT ticket_id FROM app.approval_requests WHERE id = :id")
_TOOK_OVER = text(
    "SELECT 1 FROM app.ticket_takeovers WHERE ticket_id = :ticket_id AND user_id = :user_id LIMIT 1"
)
_EFFECTIVE_STATUS = text("SELECT status FROM app.approval_status WHERE id = :id")


async def _lock_ticket(session: AsyncSession, ticket_id: UUID) -> Ticket | None:
    return await session.get(Ticket, ticket_id, with_for_update=True, populate_existing=True)


async def _lock_request(session: AsyncSession, approval_id: UUID) -> ApprovalRequest:
    stmt = (
        select(ApprovalRequest)
        .where(ApprovalRequest.id == approval_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one()


def _current_actions(req: ApprovalRequest) -> list[dict[str, Any]]:
    return list(req.approved_actions if req.approved_actions is not None else req.actions)


def _flags(ticket: Ticket) -> frozenset[str]:
    return frozenset(str(f) for f in (ticket.flags or []))


# --- policy re-evaluation -----------------------------------------------------------------------
def _as_list(value: Any) -> list[Any]:
    return cast(list[Any], value) if isinstance(value, list) else []


def _verdict_json(req: ApprovalRequest, index: int) -> Mapping[str, Any] | None:
    verdicts = _as_list(req.verdicts)
    item = verdicts[index] if index < len(verdicts) else None
    return cast(Mapping[str, Any], item) if isinstance(item, Mapping) else None


def _evaluate(
    req: ApprovalRequest, index: int, amount: Mapping[str, Any] | None
) -> PolicyVerdict | None:
    """The action's policy re-run on the stored facts (with `requested_amount := amount` when
    given); None for an action without a policy. Raises PolicyError/ValidationError/KeyError
    when the stored facts cannot be evaluated."""
    stored = _verdict_json(req, index)
    if stored is None:
        return None
    policy_id = str(stored["policy_id"])
    facts_list = _as_list(req.policy_facts)
    facts_json = dict(cast(Mapping[str, Any], facts_list[index]))
    model = FACTS_BY_POLICY[policy_id]
    if amount is not None and "requested_amount" in model.model_fields:
        facts_json["requested_amount"] = dict(amount)
    return evaluate(policy_id, model.model_validate(facts_json))


def _gate_action(action: Mapping[str, Any]) -> GateAction:
    return GateAction.model_validate(
        {"action_type": action.get("action_type"), "tier": action.get("tier")}
    )


def _recomputed_approvers(
    req: ApprovalRequest, actions: Sequence[Mapping[str, Any]], flags: frozenset[str]
) -> set[str]:
    """S11: the gate's key roles for every action of the current revision. An action whose
    stored facts cannot be re-evaluated adds nothing here (commerce-mcp stays the last line)."""
    needed: set[str] = set()
    for index, action in enumerate(actions):
        payload = action.get("payload")
        amount = payload.get("amount") if isinstance(payload, Mapping) else None
        try:
            verdict = _evaluate(
                req, index, cast(Mapping[str, Any], amount) if isinstance(amount, Mapping) else None
            )
            needed |= approvers_for(_gate_action(action), verdict=verdict, flags=flags)
        except (PolicyError, ValidationError, KeyError, IndexError, TypeError, ValueError):
            _log.warning("approval.recompute_skipped", approval_id=str(req.id), action_index=index)
    return needed & set(KEY_ROLES)


@dataclass(frozen=True)
class EditResult:
    actions: list[dict[str, Any]]
    approvers: set[str]
    policy_version: str
    amount_from: int
    amount_to: int


def _edit(req: ApprovalRequest, edited: EditedAction | None, flags: frozenset[str]) -> EditResult:
    """§3.4: the checks in order, then the edited actions of the new revision."""
    if edited is None:
        raise ApiError(422, "edit_not_allowed")
    current = _current_actions(req)
    original = _as_list(req.actions)
    index = edited.action_index
    if not 0 <= index < len(current) or index >= len(original):
        raise ApiError(422, "edit_not_allowed")
    action = current[index]
    payload = action.get("payload")
    amount = payload.get("amount") if isinstance(payload, Mapping) else None
    proposed = cast(Mapping[str, Any], original[index]).get("payload")
    proposed_amount = proposed.get("amount") if isinstance(proposed, Mapping) else None
    if (
        action.get("action_type") not in MONEY_TOOLS
        or not isinstance(amount, Mapping)
        or not isinstance(proposed_amount, Mapping)
    ):
        raise ApiError(422, "edit_not_allowed")
    current_amount = cast(Mapping[str, Any], amount)
    original_amount = cast(Mapping[str, Any], proposed_amount)
    if edited.amount.currency != current_amount.get("currency"):
        raise ApiError(422, "edit_currency_mismatch")
    if edited.amount.amount_minor <= 0:
        raise ApiError(422, "invalid_amount")
    if edited.amount.amount_minor > int(original_amount["amount_minor"]):
        raise ApiError(422, "edit_exceeds_proposed_amount")
    new_amount = Money(amount_minor=edited.amount.amount_minor, currency=edited.amount.currency)
    try:
        verdict = _evaluate(req, index, new_amount.model_dump(mode="json"))
    except (PolicyError, ValidationError, KeyError, IndexError, TypeError, ValueError):
        verdict = None
    if verdict is None:
        raise ApiError(422, "edit_not_allowed")
    if verdict.decision not in ("auto_approve", "needs_approval"):
        raise ApiError(
            422,
            "edit_rejected_by_policy",
            {"decision": verdict.decision, "rule_ids": list(verdict.rule_ids)},
        )
    new_action = copy.deepcopy(dict(action))
    new_payload = dict(cast(Mapping[str, Any], new_action["payload"]))
    new_payload["amount"] = new_amount.model_dump(mode="json")
    new_action["payload"] = new_payload
    new_action["payload_hash"] = payload_hash(str(action["action_type"]), req.buyer_id, new_payload)
    actions = [copy.deepcopy(dict(a)) for a in current]
    actions[index] = new_action
    approvers = set(approvers_for(_gate_action(action), verdict=verdict, flags=flags))
    return EditResult(
        actions=actions,
        approvers=approvers & set(KEY_ROLES),
        policy_version=verdict.policy_version,
        amount_from=int(current_amount["amount_minor"]),
        amount_to=new_amount.amount_minor,
    )


# --- the approver's reply text (M6.1 change F) ------------------------------------------------
def _action_amounts(actions: Sequence[Mapping[str, Any]]) -> set[tuple[int, str]]:
    found: set[tuple[int, str]] = set()
    for action in actions:
        payload = action.get("payload")
        amount = payload.get("amount") if isinstance(payload, Mapping) else None
        if isinstance(amount, Mapping):
            fields = cast(Mapping[str, Any], amount)
            minor, currency = fields.get("amount_minor"), fields.get("currency")
            if isinstance(minor, int) and isinstance(currency, str):
                found.add((minor, currency))
    return found


def reply_text_findings(
    reply_text: str,
    actions: Sequence[Mapping[str, Any]],
    *,
    language: str | None,
    verdicts: Sequence[Mapping[str, Any]] = (),
    recipient: str | None = None,
    own_domains: Iterable[str] = DEFAULT_OWN_DOMAINS,
    evidence_snapshot: object = None,
    message_id: UUID | str | None = None,
) -> list[dict[str, str]]:
    """The code checks of an approver's text (change F: they block): a blank text is
    `empty_reply`; every money amount of the text must be the amount of one of the actions the
    decision approves (after an edit, the edited amount; the superseded one is refused) else
    `amount_mismatch`. M6.2b adds the output guard's code checks (`guards.output`): a
    percentage no verdict carries (`unauthorized_discount`), internal data (`internal_data`),
    another party's email, phone, IBAN or street address (`other_party_pii`; the ticket's sender
    and our own domains are not other parties). A detail names a kind or the amount in minor
    units, never the text. M6 gate round 1: amounts in ordinary written forms are read by the one
    shared reader (`common.money_text`), and a number beside a currency or percent word that
    cannot be read is `unreadable_amount`; M6 gate round 2: a number beside a month name that
    is no complete date is `unreadable_date`.

    Owner ruling 2026-12-22: the text is read with the lists of `language`, the language of the
    message's latest draft (lead ruling L2); a missing or unknown one refuses the text
    (`unknown_language`) whatever it says. The language check runs on the text and on each of its
    sentences (`wrong_language`, L9). With the evidence of the run that wrote the draft
    (`reply_drafts.evidence_snapshot`, version 4): every complete date traces to it
    (`untraced_commitment`, B1), every digit number of a commitment sentence is accounted for
    and every web address is held (`untraced_number`, B2); without a valid snapshot a text with
    anything those checks need fails closed (L10). A check that raises refuses the text with
    `check_failed` (a 422), never an error of the request."""
    if not reply_text.strip():
        return [{"check": "empty_reply", "detail": "the reply text is empty"}]
    if language not in LANGUAGES:
        return [{"check": UNKNOWN_LANGUAGE, "detail": UNKNOWN_LANGUAGE_DETAIL}]
    try:
        return _reply_text_checks_of(
            reply_text,
            actions,
            lang=language,
            verdicts=verdicts,
            recipient=recipient,
            own_domains=tuple(own_domains),
            evidence_snapshot=evidence_snapshot,
            message_id=None if message_id is None else str(message_id),
        )
    except Exception as err:  # S4: the text is refused, the request does not fail
        _log.warning("reply_text_check_failed", error=type(err).__name__)
        return [{"check": CHECK_FAILED, "detail": "the checks of the text failed; it is refused"}]


def _reply_text_checks_of(
    reply_text: str,
    actions: Sequence[Mapping[str, Any]],
    *,
    lang: str,
    verdicts: Sequence[Mapping[str, Any]],
    recipient: str | None,
    own_domains: tuple[str, ...],
    evidence_snapshot: object,
    message_id: str | None,
) -> list[dict[str, str]]:
    allowed = _action_amounts(actions)  # the payload's amounts only
    findings: list[dict[str, str]] = []
    for money in amounts_in_text(reply_text, lang=lang):
        if (money.amount_minor, money.currency) not in allowed:
            findings.append(
                {
                    "check": "amount_mismatch",
                    "detail": f"{money.currency} {money.amount_minor} (minor units) is not an"
                    " amount of the approved actions",
                }
            )
    findings += [
        {
            "check": "unreadable_amount",
            "detail": "a number beside a currency or percent word cannot be read (a number word"
            " or a multiplier); write it in digits",
        }
        for _ in unreadable_amounts(reply_text, lang=lang)
    ]
    findings += [
        {
            "check": "unreadable_date",
            "detail": "a number beside a month name cannot be read as a complete date; write"
            " the day, month and year",
        }
        for _ in unreadable_dates(reply_text, lang=lang)
    ]
    allowed_percentages = evidence_from(verdicts=verdicts).percentages
    for pct in dict.fromkeys(extract_percentages(reply_text, lang=lang)):
        if pct not in allowed_percentages:
            findings.append(
                {
                    "check": "unauthorized_discount",
                    "detail": f"a percentage of {pct} that no verdict carries",
                }
            )
    findings += evidence_checks(
        reply_text, evidence_snapshot, lang=lang, own_domains=own_domains, message_id=message_id
    )
    findings += [f.as_dict() for f in internal_data_findings(reply_text)]
    findings += [
        f.as_dict() for f in pii_findings(reply_text, recipient=recipient, own_domains=own_domains)
    ]
    findings += [f.as_dict() for f in language_findings(reply_text, lang, sentences_of=reply_text)]
    return findings


def evidence_checks(
    reply_text: str,
    snapshot: object,
    *,
    lang: str,
    own_domains: Iterable[str] = DEFAULT_OWN_DOMAINS,
    message_id: str | None = None,
) -> list[dict[str, str]]:
    """The checks of an approver's text that need the evidence of the run (owner ruling
    2026-12-22): its dates (B1), the digit numbers of its commitment sentences (B2) and its web
    addresses. No valid snapshot (an older version, another message, none): one finding when the
    text has anything these checks need, none otherwise (L10)."""
    try:
        evidence = ReplyEvidence.from_json(snapshot, message_id=message_id)
    except ValueError:
        if not in_scope_numbers(reply_text, lang=lang):
            return []
        return [
            {
                "check": UNTRACED_NUMBER,
                "detail": "the evidence of the run is not available for this draft, so no number"
                " in the text can be traced; ask the agent for a new draft",
            }
        ]
    found = traced_date_findings(reply_text, evidence, lang=lang)
    found += commitment_number_findings(reply_text, evidence, lang=lang)
    found += address_findings(reply_text, evidence, own_domains=own_domains)
    found += bank_detail_findings(reply_text, evidence, lang=lang)
    return [f.as_dict() for f in found]


async def _reply_text_checks(
    session: AsyncSession,
    req: ApprovalRequest,
    edit: EditResult | None,
    reply_text: str,
    own_domains: Iterable[str],
) -> list[dict[str, str]]:
    approved = edit.actions if edit is not None else _current_actions(req)
    message = await session.get(Message, req.message_id)
    return reply_text_findings(
        reply_text,
        approved,
        language=await draft_language(session, req.message_id),
        verdicts=[v for v in _as_list(req.verdicts) if isinstance(v, Mapping)],
        recipient=message.from_addr if message is not None else None,
        own_domains=own_domains,
        evidence_snapshot=await draft_evidence(session, req.message_id),
        message_id=req.message_id,
    )


async def draft_language(session: AsyncSession, message_id: UUID) -> str:
    """Lead ruling L2: the language of the message's latest draft (code decided it), the same for
    the checks of an approver's text and for the draft version that stores it; a message with no
    draft at all gets `NO_DRAFT_LANGUAGE`. A stored language that is missing or unknown is
    returned as it is, and the checks refuse the text."""
    stmt = (
        select(ReplyDraft.language)
        .where(ReplyDraft.message_id == message_id)
        .order_by(ReplyDraft.version.desc())
        .limit(1)
    )
    rows = (await session.execute(stmt)).all()
    if not rows:
        return NO_DRAFT_LANGUAGE
    return rows[0][0]


async def draft_evidence(session: AsyncSession, message_id: UUID) -> object:
    """M6 gate 3: the evidence snapshot of the latest draft the agent wrote for the message (an
    approver's version carries its draft's snapshot too); None when there is none."""
    stmt = (
        select(ReplyDraft.evidence_snapshot)
        .where(ReplyDraft.message_id == message_id, ReplyDraft.author == "agent")
        .order_by(ReplyDraft.version.desc())
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def reply_text_precheck(
    session: AsyncSession,
    user: AuthenticatedUser,
    approval_id: UUID,
    body: DecisionBody,
    *,
    own_domains: Iterable[str] = DEFAULT_OWN_DOMAINS,
) -> tuple[UUID, UUID] | None:
    """Before the decision transaction (no lock, nothing written): (ticket_id, message_id) of
    the request when the advisory Haiku check of `body.reply_text` should run, i.e. the user is
    an approver, the decision is approve/edit, the request exists and the code checks of the
    text pass on the current rows; else None. `decide` repeats every check under its locks."""
    if body.reply_text is None or body.decision not in ("approve", "edit"):
        return None
    if not user.roles & KEY_ROLES:
        return None
    req = await session.get(ApprovalRequest, approval_id)
    if req is None:
        return None
    ticket = await session.get(Ticket, req.ticket_id)
    if ticket is None:
        return None
    try:
        edit = _edit(req, body.edited_action, _flags(ticket)) if body.decision == "edit" else None
    except ApiError:
        return None
    if await _reply_text_checks(session, req, edit, body.reply_text, own_domains):
        return None
    return (req.ticket_id, req.message_id)


async def advisory_findings(
    reply_guard: ReplyGuard | None, reply_text: str, *, ticket_id: UUID, message_id: UUID
) -> list[dict[str, str]]:
    """Change F: the Haiku check of a human's text, awaited only after the code checks passed.
    Its findings are advisory (source `guard`); an exception or a timeout is one finding
    `guard_unavailable` (nothing of the error is kept)."""
    if reply_guard is None:
        return []
    try:
        found = await asyncio.wait_for(
            reply_guard(reply_text, ticket_id=ticket_id, message_id=message_id),
            timeout=REPLY_GUARD_TIMEOUT_S,
        )
    except Exception as err:
        _log.warning("approval.reply_guard_unavailable", error_type=type(err).__name__)
        return [
            {
                "check": GUARD_UNAVAILABLE,
                "detail": "the output guard gave no answer",
                "source": "guard",
            }
        ]
    return [
        {
            "check": str(f.get("check")),
            "detail": str(f.get("detail") or "")[:200],
            "source": "guard",
        }
        for f in found
        if isinstance(f, Mapping)
    ]


async def _store_reply_text(
    session: AsyncSession,
    req: ApprovalRequest,
    user: AuthenticatedUser,
    reply_text: str,
    findings: Sequence[Mapping[str, str]] = (),
) -> None:
    """The approver's text as the next draft version of the request's message (status
    `approved`, author and `edited_by` the user); the earlier versions become `superseded`."""
    rows = (
        (
            await session.execute(
                select(ReplyDraft)
                .where(ReplyDraft.message_id == req.message_id)
                .order_by(ReplyDraft.version)
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    latest = next((r for r in reversed(rows) if r.status != "superseded"), None)
    for row in rows:
        if row.status != "superseded":
            row.status = "superseded"
    language = await draft_language(session, req.message_id)  # the language of the checks
    if latest is not None:
        kind, subject = latest.kind, latest.subject
    else:
        ticket = await session.get(Ticket, req.ticket_id)
        message = await session.get(Message, req.message_id)
        original = " ".join(((message.subject if message else None) or "").split())
        ref = ticket.ref if ticket is not None else ""
        kind, subject = "reply", f"[{ref}] Re: {original}".strip()
    session.add(
        ReplyDraft(
            id=uuid4(),
            ticket_id=req.ticket_id,
            message_id=req.message_id,
            version=(rows[-1].version if rows else 0) + 1,
            kind=kind,
            language=language,
            subject=subject,
            body_text=reply_text,
            paragraphs=[],
            citations=[],
            commitments=[],
            status="approved",
            author=_actor(user),
            edited_by=user.user_id,
            findings=[dict(f) for f in findings],
            # M6 gate 3: the approver's text was judged by the evidence of the agent's draft
            evidence_snapshot=next(
                (r.evidence_snapshot for r in reversed(rows) if r.author == "agent"), None
            ),
        )
    )
    await session.flush()


# --- takeover (§6.4) -----------------------------------------------------------------------------
async def take_over(
    session: AsyncSession, ticket: Ticket, user: AuthenticatedUser, now: datetime
) -> list[UUID]:
    """Assign the ticket to `user` and end its pending requests; returns their ids (to resume).
    The caller holds the ticket lock."""
    actor = _actor(user)
    current = TicketStatus(ticket.status)
    if current is TicketStatus.ESCALATED:
        if not user.roles & ESCALATED_TAKEOVER_ROLES:
            raise ApiError(403, "role_not_permitted")
    elif current in TAKEOVER_TO_IN_PROGRESS:
        await set_status(session, ticket, TicketStatus.IN_PROGRESS, actor=actor)
    previous = ticket.assignee_id
    ticket.assignee_id = str(user.user_id)
    ticket.updated_at = now
    session.add(TicketTakeover(id=uuid4(), ticket_id=ticket.id, user_id=user.user_id, at=now))
    pending = (
        (
            await session.execute(
                select(ApprovalRequest)
                .where(ApprovalRequest.ticket_id == ticket.id, ApprovalRequest.status == AWAITING)
                .order_by(ApprovalRequest.requested_at, ApprovalRequest.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    ids: list[UUID] = []
    for req in pending:
        req.status = "taken_over"
        req.requested_by_user_id = user.user_id
        req.decided_at = now
        ids.append(req.id)
    await session.flush()
    for approval_id in ids:
        await append_event(
            session,
            ticket_id=ticket.id,
            type="approval.taken_over",
            actor=actor,
            payload={"approval_id": str(approval_id), "user_id": str(user.user_id)},
        )
    await append_event(
        session,
        ticket_id=ticket.id,
        type="ticket.taken_over",
        actor=actor,
        payload={
            "user_id": str(user.user_id),
            "open_approvals": [str(i) for i in ids],
            "previous_assignee": previous,
        },
    )
    return ids


async def takeover_ticket(
    session: AsyncSession, user: AuthenticatedUser, ticket_id: UUID, now: datetime
) -> Outcome:
    if not user.roles & TAKEOVER_ROLES:
        raise ApiError(403, "role_not_permitted")
    ticket = await _lock_ticket(session, ticket_id)
    if ticket is None:
        raise ApiError(404, "not_found")
    ids = await take_over(session, ticket, user, now)
    body = {
        "ticket_id": str(ticket.id),
        "status": ticket.status,
        "assignee_id": ticket.assignee_id,
        "open_approvals": [str(i) for i in ids],
    }
    return Outcome(body, ids)


# --- decision (§3.3) -----------------------------------------------------------------------------
async def _decision_row(
    session: AsyncSession,
    req: ApprovalRequest,
    user: AuthenticatedUser,
    body: DecisionBody,
    now: datetime,
    *,
    revision: int,
    role_key: str | None = None,
    replaces: UUID | None = None,
    policy_version: str | None = None,
) -> None:
    session.add(
        ApprovalDecision(
            id=uuid4(),
            approval_id=req.id,
            revision=revision,
            user_id=user.user_id,
            decision=body.decision,
            role_key=role_key,
            edited_action=body.edited_action.model_dump() if body.edited_action else None,
            pat_id=user.pat_id,
            policy_version=policy_version,
            comment=body.comment,
            at=now,
            replaces_decision_id=replaces,
        )
    )
    await session.flush()


async def _decided_event(
    session: AsyncSession,
    req: ApprovalRequest,
    user: AuthenticatedUser,
    decision: str,
    state: KeyState,
    *,
    role_key: str | None,
    extra: Mapping[str, Any] | None = None,
    policy_version: str | None = None,
) -> None:
    payload: dict[str, Any] = {
        "approval_id": str(req.id),
        "user_id": str(user.user_id),
        "decision": decision,
        "role_key": role_key,
        "revision": req.revision,
        "keys_given": state.given(),
        "keys_missing": state.missing(req.approvers_required),
        **(extra or {}),
    }
    await append_event(
        session,
        ticket_id=req.ticket_id,
        type="approval.decided",
        actor=_actor(user),
        payload=payload,
        policy_version=policy_version,
    )


async def decide(
    session: AsyncSession,
    user: AuthenticatedUser,
    approval_id: UUID,
    body: DecisionBody,
    *,
    now: datetime,
    signing_key: minting.SigningKey | None,
    advisory: Sequence[Mapping[str, str]] = (),
    own_domains: Iterable[str] = DEFAULT_OWN_DOMAINS,
    wall_clock: Callable[[], datetime] | None = None,
) -> Outcome:
    """`advisory`: the findings of the Haiku check of `body.reply_text`, made by the caller
    BEFORE this transaction (`reply_text_precheck`, `advisory_findings`); no model is called
    while the rows are locked."""
    is_approver = bool(user.roles & KEY_ROLES)
    ticket_id = (await session.execute(_REQUEST_TICKET, {"id": approval_id})).scalar_one_or_none()
    if ticket_id is None:
        raise ApiError(403, "role_not_permitted") if not is_approver else ApiError(404, "not_found")
    ticket = await _lock_ticket(session, ticket_id)
    req = await _lock_request(session, approval_id)
    if ticket is None:  # the foreign key makes this impossible; fail closed
        raise ApiError(404, "not_found")
    # 2. the requester or any taker of the ticket never decides
    took_over = await session.execute(_TOOK_OVER, {"ticket_id": ticket.id, "user_id": user.user_id})
    if req.requested_by_user_id == user.user_id or took_over.first() is not None:
        raise ApiError(403, "requester_cannot_approve")
    # 3. approver role
    if not is_approver:
        raise ApiError(403, "role_not_permitted")
    # 5. effective status
    status = (await session.execute(_EFFECTIVE_STATUS, {"id": req.id})).scalar_one()
    if status != AWAITING:
        raise ApiError(409, "not_pending", {"status": status})
    # 6. revision
    if body.revision != req.revision:
        raise ApiError(409, "stale_revision", {"revision": req.revision})
    # 7. the agent may still act on the ticket
    if not agent_actionable(ticket.status, ticket.assignee_id, _flags(ticket)):
        raise ApiError(409, "ticket_not_actionable")
    if body.decision in ("approve", "edit"):
        return await _give_key(
            session,
            ticket,
            req,
            user,
            body,
            now,
            signing_key,
            advisory,
            own_domains,
            wall_clock=wall_clock,
        )
    # 10. reject/takeover: a role in approvers_required
    if not user.roles & set(req.approvers_required):
        raise ApiError(403, "no_missing_key_for_role")
    if body.reply_text is not None:
        raise ApiError(422, "edit_not_allowed")
    if body.edited_action is not None:
        raise ApiError(422, "edit_not_allowed")
    state = await key_state(
        session, approval_id=req.id, ticket_id=req.ticket_id, revision=req.revision, now=now
    )
    await _decision_row(session, req, user, body, now, revision=req.revision)
    await _decided_event(session, req, user, body.decision, state, role_key=None)
    if body.decision == "reject":
        req.status = "rejected"
        req.decided_at = now
        await session.flush()
        await append_event(
            session,
            ticket_id=req.ticket_id,
            type="approval.rejected",
            actor=_actor(user),
            payload={"approval_id": str(req.id), "user_id": str(user.user_id)},
        )
        return Outcome({"approval_id": str(req.id), "status": "rejected"}, [req.id])
    ids = await take_over(session, ticket, user, now)
    return Outcome({"approval_id": str(req.id), "status": "taken_over"}, ids)


async def _give_key(
    session: AsyncSession,
    ticket: Ticket,
    req: ApprovalRequest,
    user: AuthenticatedUser,
    body: DecisionBody,
    now: datetime,
    signing_key: minting.SigningKey | None,
    advisory: Sequence[Mapping[str, str]] = (),
    own_domains: Iterable[str] = DEFAULT_OWN_DOMAINS,
    *,
    wall_clock: Callable[[], datetime] | None = None,
) -> Outcome:
    actor = _actor(user)
    flags = _flags(ticket)
    state = await key_state(
        session, approval_id=req.id, ticket_id=req.ticket_id, revision=req.revision, now=now
    )
    # 8. one key per user per revision; the user must hold a missing required role. An edit's
    # key is the first key of the NEW revision (§3.4), where no key is given yet: the editor
    # needs a required role, and the keys of the current revision do not matter.
    if body.decision == "edit":
        role = key_to_give(user.roles, req.approvers_required, KeyState())
    else:
        if user.user_id in state.givers:
            raise ApiError(403, "distinct_approvers_required")
        role = key_to_give(user.roles, req.approvers_required, state)
    if role is None:
        raise ApiError(403, "no_missing_key_for_role")
    # 9. edit checks (§3.4); then the code checks of the reply text (M6.1 change F) against
    # the actions this decision approves; a finding refuses the decision, nothing is written
    if body.decision != "edit" and body.edited_action is not None:
        raise ApiError(422, "edit_not_allowed")
    edit = _edit(req, body.edited_action, flags) if body.decision == "edit" else None
    if body.reply_text is not None:
        # the code checks again, on the locked rows: a change since the precheck wins
        findings = await _reply_text_checks(session, req, edit, body.reply_text, own_domains)
        if findings:
            raise ApiError(422, REPLY_TEXT_REJECTED, {"findings": findings})
    before = set(req.approvers_required)
    required = set(before)
    extra: dict[str, Any] = {}
    policy_version: str | None = None
    if edit is not None:
        required |= edit.approvers
        req.revision = req.revision + 1
        req.approved_actions = edit.actions
        policy_version = edit.policy_version
        extra = {
            "action_index": body.edited_action.action_index if body.edited_action else None,
            "amount_from": edit.amount_from,
            "amount_to": edit.amount_to,
        }
        await _decision_row(
            session,
            req,
            user,
            body,
            now,
            revision=req.revision,
            role_key=role,
            policy_version=policy_version,
        )
    else:
        head = state.heads.get(role)
        await _decision_row(
            session,
            req,
            user,
            body,
            now,
            revision=req.revision,
            role_key=role,
            replaces=head.decision_id if head is not None else None,
        )
    if body.reply_text is not None:
        # change F: the advisory Haiku findings were made before this transaction
        await _store_reply_text(session, req, user, body.reply_text, advisory)
        extra = {**extra, "reply_edited": True}
    # S11: approvers recomputed from the stored facts; widen only
    required |= _recomputed_approvers(req, _current_actions(req), flags)
    if required != before:
        req.approvers_required = sorted(required)
        await session.flush()
        await append_event(
            session,
            ticket_id=req.ticket_id,
            type="approval.approvers_widened",
            actor=actor,
            payload={
                "approval_id": str(req.id),
                "user_id": str(user.user_id),
                "added": sorted(required - before),
                "approvers_required": sorted(required),
            },
        )
    await session.flush()
    # S10: every key of the revision re-checked now
    state = await key_state(
        session, approval_id=req.id, ticket_id=req.ticket_id, revision=req.revision, now=now
    )
    for key in state.new_invalidations():
        await append_event(
            session,
            ticket_id=req.ticket_id,
            type=KEY_INVALIDATED,
            actor=actor,
            payload={
                "approval_id": str(req.id),
                "decision_id": str(key.decision_id),
                "user_id": str(key.user_id),
                "role_key": key.role_key,
                "cause": key.cause,
            },
        )
    await _decided_event(
        session,
        req,
        user,
        body.decision,
        state,
        role_key=role,
        extra=extra,
        policy_version=policy_version,
    )
    missing = state.missing(req.approvers_required)
    if missing:
        await session.flush()
        return Outcome(
            {
                "approval_id": str(req.id),
                "status": AWAITING,
                "revision": req.revision,
                "keys_missing": missing,
            }
        )
    # the last key: mint, then approve
    approvers = [minting.Approver(k.user_id, k.role_key) for k in state.approvers()]
    actions = _current_actions(req)
    minted = await minting.mint_tokens(
        session,
        signing_key,
        approval_id=req.id,
        ticket_id=req.ticket_id,
        actions=actions,
        approvers=approvers,
        now=now,
        wall_clock=wall_clock,
    )
    req.status = "approved"
    req.approved_actions = [copy.deepcopy(dict(a)) for a in actions]
    req.decided_at = now
    await session.flush()
    await append_event(
        session,
        ticket_id=req.ticket_id,
        type="approval.approved",
        actor=actor,
        payload={
            "approval_id": str(req.id),
            "user_id": str(user.user_id),
            "approver_ids": [str(a.user_id) for a in approvers],
            "approver_roles": [a.role_key for a in approvers],
            "revision": req.revision,
            "jtis": [str(m.jti) for m in minted],
        },
    )
    return Outcome(
        {"approval_id": str(req.id), "status": "approved", "revision": req.revision,
         "keys_missing": []},
        [req.id],
    )  # fmt: skip


SessionFactory = Callable[[], AsyncSession]

__all__ = [
    "DecisionBody",
    "Outcome",
    "ReplyGuard",
    "SessionFactory",
    "advisory_findings",
    "decide",
    "reply_text_findings",
    "reply_text_precheck",
    "take_over",
    "takeover_ticket",
]
