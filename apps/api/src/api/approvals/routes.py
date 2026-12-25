"""Routes of the approval API (m5b-plan §3.2). Authentication ran before routing
(`api.auth.PatAuthMiddleware`); roles are the user's roles of this request.

| Method | Path | Roles |
|---|---|---|
| GET | /v1/approvals?status=awaiting_approval&role= | supervisor, finance, compliance |
| GET | /v1/approvals/{id} | supervisor, finance, compliance |
| POST | /v1/approvals/{id}/decision | supervisor, finance (§3.3) |
| POST | /v1/tickets/{id}/takeover | specialist, supervisor, finance, compliance, admin (§6.4) |

The decorators' `docs(...)` only document (M7.B2, contracts/openapi-console.json): a returned
`JSONResponse` is not checked by FastAPI; the API tests check it against the models.

Every approvals request first purges expired token rows and those of closed requests (§2.6).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Sequence
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.approvals import minting, service
from api.approvals.errors import ApiError
from api.approvals.keys import is_overdue, key_state, key_states
from api.auth import AuthenticatedUser, authenticated_user
from api.console.citations import Citations
from api.console.effects import approval_effect, registered_claim
from api.console.models import KeyRole, RequestStatus
from api.console.operations import docs
from common.logging import get_logger

_log = get_logger(__name__)

READ_ROLES = frozenset({"supervisor", "finance", "compliance"})
QUEUE_LIMIT = 500

_PURGE = text(
    "DELETE FROM app.approval_tokens t WHERE t.expires_at < now() OR EXISTS ("
    " SELECT 1 FROM app.approval_request_closures c WHERE c.approval_id = t.approval_id)"
)
_QUEUE = text(
    "SELECT r.id, r.ticket_id, t.ticket_no, r.round, r.tier, r.approvers_required,"
    " r.assigned_to, r.due_at, r.revision, s.status, t.flags AS ticket_flags"
    " FROM app.approval_requests r"
    " JOIN app.approval_status s ON s.id = r.id"
    " JOIN app.tickets t ON t.id = r.ticket_id"
    " WHERE s.status = :status ORDER BY r.due_at, r.id LIMIT :limit"
)
_DETAIL = text(
    "SELECT r.*, t.ticket_no, t.flags AS ticket_flags, s.status AS effective_status,"
    " s.closure_reason"
    " FROM app.approval_requests r"
    " JOIN app.approval_status s ON s.id = r.id"
    " JOIN app.tickets t ON t.id = r.ticket_id"
    " WHERE r.id = :id"
)
_DECISIONS = text(
    "SELECT d.id, d.revision, d.user_id, u.name AS user_name, d.decision, d.role_key,"
    " d.edited_action, d.policy_version, d.comment, d.at, d.replaces_decision_id"
    " FROM app.approval_decisions d JOIN app.users u ON u.id = d.user_id"
    " WHERE d.approval_id = :id ORDER BY d.at, d.id"
)

# M6.1: the latest non-superseded draft of the request's message, and its stored photos
_DRAFT = text(
    "SELECT id, version, kind, language, subject, body_text, status, findings, citations"
    " FROM app.reply_drafts"
    " WHERE message_id = :m AND status <> 'superseded' ORDER BY version DESC LIMIT 1"
)
_PHOTOS = text(
    "SELECT id, filename, vision_summary FROM app.attachments WHERE message_id = :m"
    " AND lower(mime) LIKE 'image/%' AND NOT quarantined ORDER BY filename, id"
)
# M7b.6: the requests of the same message that were carried out before this one
_EARLIER = text(
    "SELECT coalesce(r.approved_actions, r.actions) AS actions FROM app.approval_requests r"
    " JOIN app.approval_status s ON s.id = r.id"
    " WHERE r.message_id = :m AND r.round < :round AND s.status = 'consumed'"
)


class ResumeEnqueuer(Protocol):
    async def enqueue_resume(self, approval_id: UUID) -> None: ...


SessionFactory = Callable[[], AsyncSession]


async def purge_tokens(session_factory: SessionFactory) -> None:
    """Delete token rows that are expired or belong to a closed request (§2.6)."""
    try:
        async with session_factory() as session, session.begin():
            await session.execute(_PURGE)
    except Exception as err:
        _log.warning("approval.purge_failed", error_type=type(err).__name__)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _shown_actions(actions: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Without `evidence_uris`, the storage addresses of a claim's photos (rest-api.md, "Never
    returned"); the photos themselves are in `photos`."""
    return [
        {**a, "payload": {k: v for k, v in a["payload"].items() if k != "evidence_uris"}}
        if isinstance(a.get("payload"), dict)
        else a
        for a in actions
    ]


def build_router(
    *,
    session_factory: SessionFactory,
    enqueuer: ResumeEnqueuer,
    signing_key: Callable[[], minting.SigningKey | None],
    clock: Callable[[], datetime],
    reply_guard: service.ReplyGuard | None = None,
    own_domains: Iterable[str] = service.DEFAULT_OWN_DOMAINS,
    wall_clock: Callable[[], datetime] | None = None,
    public_demo: bool = False,
) -> APIRouter:
    """`wall_clock` (M6.4): the real clock for the token rows' expiry, given only when the api
    runs on a fixed clock (`mint_tokens`)."""
    router = APIRouter(prefix="/v1")
    domains = frozenset(own_domains)

    def require(user: AuthenticatedUser, roles: frozenset[str]) -> None:
        if not user.roles & roles:
            raise ApiError(403, "role_not_permitted")

    async def resume(ids: Sequence[UUID]) -> bool:
        ok = True
        for approval_id in ids:
            try:
                await enqueuer.enqueue_resume(approval_id)
            except Exception as err:
                ok = False
                _log.error(
                    "approval.resume_enqueue_failed",
                    approval_id=str(approval_id),
                    error_type=type(err).__name__,
                )
        return ok

    async def run(
        work: Callable[[AsyncSession], Awaitable[service.Outcome]],
    ) -> JSONResponse:
        try:
            async with session_factory() as session, session.begin():
                outcome = await work(session)
        except ApiError as err:
            return err.response()
        except minting.MintFailed as err:
            code = err.code
            del err  # nothing of the failure is logged or returned (§2.6)
            return JSONResponse({"error": code}, status_code=500)
        body = dict(outcome.body)
        if outcome.resume or body.get("status") in ("approved", "rejected", "taken_over"):
            body["resume_enqueued"] = await resume(outcome.resume)
        return JSONResponse(body)

    @router.get("/approvals", **docs("approvals_list"))
    async def queue(  # pyright: ignore[reportUnusedFunction]
        user: AuthenticatedUser = Depends(authenticated_user),  # noqa: B008
        status: RequestStatus = "awaiting_approval",
        role: KeyRole | None = None,
    ) -> JSONResponse:
        await purge_tokens(session_factory)
        try:
            require(user, READ_ROLES)
        except ApiError as err:
            return err.response()
        now = clock()
        items: list[dict[str, Any]] = []
        async with session_factory() as session:
            rows = (await session.execute(_QUEUE, {"status": status, "limit": QUEUE_LIMIT})).all()
            states = await key_states(
                session, [(r.id, r.ticket_id, r.revision) for r in rows], now=now
            )
            for r in rows:
                state = states[r.id]
                missing = state.missing(r.approvers_required)
                if role is not None and role not in missing:
                    continue
                items.append(
                    {
                        "id": str(r.id),
                        "ticket_id": str(r.ticket_id),
                        "ticket_no": r.ticket_no,
                        "round": r.round,
                        "tier": r.tier,
                        "revision": r.revision,
                        "approvers_required": list(r.approvers_required),
                        "keys_given": state.given(),
                        "keys_missing": missing,
                        "assigned_to": r.assigned_to,
                        "due_at": _iso(r.due_at),
                        "overdue": is_overdue(r.status, r.due_at, now),
                        "status": r.status,
                        "ticket_flags": r.ticket_flags,
                    }
                )
        return JSONResponse({"items": items})

    @router.get("/approvals/{approval_id}", **docs("approvals_detail"))
    async def detail(  # pyright: ignore[reportUnusedFunction]
        approval_id: UUID,
        user: AuthenticatedUser = Depends(authenticated_user),  # noqa: B008
    ) -> JSONResponse:
        await purge_tokens(session_factory)
        try:
            require(user, READ_ROLES)
        except ApiError as err:
            return err.response()
        async with session_factory() as session:
            r = (await session.execute(_DETAIL, {"id": approval_id})).mappings().one_or_none()
            if r is None:
                return ApiError(404, "not_found").response()
            now = clock()
            state = await key_state(
                session,
                approval_id=approval_id,
                ticket_id=r["ticket_id"],
                revision=r["revision"],
                now=now,
            )
            decisions = (await session.execute(_DECISIONS, {"id": approval_id})).mappings().all()
            draft = (await session.execute(_DRAFT, {"m": r["message_id"]})).mappings().first()
            photos = (await session.execute(_PHOTOS, {"m": r["message_id"]})).mappings().all()
            cited = [] if draft is None else list(draft["citations"])
            sources = await Citations.load(session, [cited])
            done = {"m": r["message_id"], "round": r["round"]}
            earlier = (await session.execute(_EARLIER, done)).scalars().all()
        actions = r["approved_actions"] if r["approved_actions"] is not None else r["actions"]
        return JSONResponse(
            {
                "id": str(r["id"]),
                "ticket_id": str(r["ticket_id"]),
                "ticket_no": r["ticket_no"],
                "message_id": str(r["message_id"]),
                "round": r["round"],
                "tier": r["tier"],
                "status": r["effective_status"],
                "closure_reason": r["closure_reason"],
                "revision": r["revision"],
                "approvers_required": list(r["approvers_required"]),
                "keys_given": state.given(),
                "keys_missing": state.missing(r["approvers_required"]),
                "assigned_to": r["assigned_to"],
                "requested_at": _iso(r["requested_at"]),
                "due_at": _iso(r["due_at"]),
                "overdue": is_overdue(r["effective_status"], r["due_at"], now),
                "decided_at": _iso(r["decided_at"]),
                "ticket_flags": r["ticket_flags"],
                "effect": approval_effect(
                    actions,
                    r["verdicts"],
                    keys=len(r["approvers_required"]),
                    after_claim=registered_claim(earlier, actions),
                ),
                "actions": _shown_actions(actions),
                "proposed_actions": _shown_actions(r["actions"]),
                "verdicts": r["verdicts"],
                "decisions": [
                    {
                        "id": str(d["id"]),
                        "revision": d["revision"],
                        "user_id": str(d["user_id"]),
                        "user_name": d["user_name"],
                        "decision": d["decision"],
                        "role_key": d["role_key"],
                        "edited_action": d["edited_action"],
                        "policy_version": d["policy_version"],
                        "comment": d["comment"],
                        "at": _iso(d["at"]),
                        "replaces_decision_id": (
                            str(d["replaces_decision_id"]) if d["replaces_decision_id"] else None
                        ),
                    }
                    for d in decisions
                ],
                "draft_reply": None
                if draft is None
                else {
                    "draft_id": str(draft["id"]),
                    "version": draft["version"],
                    "kind": draft["kind"],
                    "language": draft["language"],
                    "subject": draft["subject"],
                    "body_text": draft["body_text"],
                    "status": draft["status"],
                    # M6.2b: the output guard's findings on this version [{check, detail, source}]
                    "findings": list(draft["findings"] or []),
                    "citations": [c.model_dump(mode="json") for c in sources.of(cited)],
                },
                "photos": [
                    {
                        "attachment_id": str(p["id"]),
                        "filename": p["filename"],
                        "summary": p["vision_summary"],
                    }
                    for p in photos
                ],
            }
        )

    @router.post("/approvals/{approval_id}/decision", **docs("approvals_decide"))
    async def decision(  # pyright: ignore[reportUnusedFunction]
        approval_id: UUID,
        body: service.DecisionBody,
        user: AuthenticatedUser = Depends(authenticated_user),  # noqa: B008
    ) -> JSONResponse:
        if public_demo and (body.decision in ("reject", "edit") or body.edited_action is not None):
            return ApiError(403, "not_in_public_demo").response()  # no recorded answer after it
        await purge_tokens(session_factory)
        key = signing_key()
        now = clock()
        # change F (M6.2b): the advisory Haiku check of an approver's text runs BEFORE the
        # decision transaction (no model call while rows are locked), only when the code
        # checks pass on the current rows; `decide` repeats every check under its locks
        advisory: list[dict[str, str]] = []
        if reply_guard is not None and body.reply_text is not None:
            async with session_factory() as session:
                target = await service.reply_text_precheck(
                    session, user, approval_id, body, own_domains=domains
                )
                await session.rollback()
            if target is not None:
                advisory = await service.advisory_findings(reply_guard, body.reply_text, target)
        return await run(
            lambda session: service.decide(
                session,
                user,
                approval_id,
                body,
                now=now,
                signing_key=key,
                advisory=advisory,
                own_domains=domains,
                wall_clock=wall_clock,
            )
        )

    @router.post("/tickets/{ticket_id}/takeover", **docs("tickets_takeover"))
    async def takeover(  # pyright: ignore[reportUnusedFunction]
        ticket_id: UUID,
        user: AuthenticatedUser = Depends(authenticated_user),  # noqa: B008
    ) -> JSONResponse:
        now = clock()
        return await run(lambda session: service.takeover_ticket(session, user, ticket_id, now))

    return router


__all__ = ["ResumeEnqueuer", "build_router", "purge_tokens"]
