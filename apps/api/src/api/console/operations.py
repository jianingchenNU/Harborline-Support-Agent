"""The console's operations: roles, answers and error codes of each (M7.B2).

`docs(<operation id>)` gives the keyword arguments of the route decorator, so that a route that
exists and one that is still planned (`api.console.contract`) are documented from the same entry.
This documents only: roles and errors are enforced by the code of the route.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from fastapi import Response
from pydantic import BaseModel

from api.console import models as m

ALL_ROLES: tuple[m.Role, ...] = ("specialist", "supervisor", "finance", "compliance", "admin")
APPROVAL_READERS: tuple[m.Role, ...] = ("supervisor", "finance", "compliance")
APPROVERS: tuple[m.Role, ...] = ("supervisor", "finance")
RELEASERS: tuple[m.Role, ...] = ("specialist", "supervisor")

STATUS_TEXT = {
    401: "Not signed in",
    403: "Not allowed",
    404: "Not found",
    409: "The state changed: load it again and decide again",
    422: "Refused as sent",
    429: "Too many requests from this address",
    503: "The demo is starting again",
    500: "The approval tokens could not be made; nothing was decided",
}
Errors = dict[int, tuple[m.ErrorCode, ...]]


@dataclass(frozen=True)
class Operation:
    summary: str
    result: type[BaseModel] | None
    errors: Errors
    roles: tuple[m.Role, ...] | None = ALL_ROLES  # None: public
    description: str | None = None
    status: int = 200
    headers: dict[str, Any] = field(default_factory=dict[str, Any])
    media_types: tuple[str, ...] = ()  # of an answer that is a file, not JSON


OPERATIONS: dict[str, Operation] = {
    "auth_login": Operation(
        "Sign in with a personal access token",
        m.SessionUser,
        {
            401: ("unauthenticated",),
            403: ("origin_not_allowed",),
            404: ("not_found",),
            422: ("validation_error",),
        },
        roles=None,
        description="Sets the session cookie. The body has no token and no session id.",
        headers={
            "Set-Cookie": {
                "description": "`__Host-hl_session`; HttpOnly; Secure; SameSite=Strict; Path=/",
                "schema": {"type": "string"},
            }
        },
    ),
    "auth_logout": Operation(
        "Sign out",
        None,
        {401: ("unauthenticated",), 403: ("origin_not_allowed",)},
        description="Ends the session and clears the cookie.",
        status=204,
    ),
    "auth_demo": Operation(
        "The public demo, and who a visitor can sign in as",
        m.PublicDemo,
        {},
        roles=None,
        description="Answers in every mode; `on` is false outside the public demo.",
    ),
    "auth_demo_sign_in": Operation(
        "Sign in to the public demo with one click",
        m.SessionUser,
        {
            403: ("origin_not_allowed",),
            404: ("not_found",),
            422: ("validation_error",),
            429: ("too_many_requests",),
            503: ("demo_not_ready",),
        },
        roles=None,
        description="404 outside the public demo. Sets the session cookie for 30 minutes at most.",
        headers={
            "Set-Cookie": {
                "description": "`__Host-hl_session`; HttpOnly; Secure; SameSite=Strict; Path=/",
                "schema": {"type": "string"},
            }
        },
    ),
    "auth_me": Operation("The signed-in person", m.SessionUser, {401: ("unauthenticated",)}),
    "tickets_list": Operation(
        "Tickets, by queue or filter",
        m.TicketList,
        {401: ("unauthenticated",), 422: ("validation_error",)},
        description="All filters given must hold. An invalid cursor is a 422.",
    ),
    "tickets_detail": Operation(
        "One ticket",
        m.TicketDetail,
        {401: ("unauthenticated",), 404: ("not_found",), 422: ("validation_error",)},
    ),
    "tickets_events": Operation(
        "The audit trail of a ticket",
        m.TicketEventList,
        {401: ("unauthenticated",), 404: ("not_found",), 422: ("validation_error",)},
    ),
    "tickets_image": Operation(
        "One photo of a buyer",
        None,
        {401: ("unauthenticated",), 404: ("not_found",), 422: ("validation_error",)},
        description="The type comes from the content. 404 also for a quarantined file, for a file"
        " that is not a JPEG, PNG, GIF or WebP image and for a file of another ticket.",
        media_types=("image/gif", "image/jpeg", "image/png", "image/webp"),
    ),
    "tickets_takeover": Operation(
        "Take a ticket over",
        m.TakeoverResult,
        {
            401: ("unauthenticated",),
            403: ("origin_not_allowed", "role_not_permitted"),
            404: ("not_found",),
            422: ("validation_error",),
        },
        description="An escalated ticket only by compliance or admin (403 `role_not_permitted`)."
        " The taker can no longer decide approvals of the ticket.",
    ),
    "drafts_release": Operation(
        "Release a held reply",
        m.ReleaseResult,
        {
            401: ("unauthenticated",),
            403: ("origin_not_allowed", "role_not_permitted"),
            404: ("not_found",),
            409: (
                "already_decided",
                "stale_draft",
                "not_held",
                "not_releasable",
                "newer_message",
            ),
            422: ("validation_error", "reply_text_rejected"),
        },
        roles=RELEASERS,
        description="Records the decision, with a changed text as a new version by this person; the"
        " worker checks again and sends, at most once.",
    ),
    "reply_check": Operation(
        "Check a text before it is sent",
        m.ReplyCheckResult,
        {
            401: ("unauthenticated",),
            403: ("origin_not_allowed", "role_not_permitted", "not_ticket_owner"),
            404: ("not_found",),
            409: ("ticket_closed", "no_verified_address"),
            422: ("validation_error",),
        },
        description="Reads only. The code checks, and the advice of the model check.",
    ),
    "tickets_close": Operation(
        "Close a ticket",
        m.CloseResult,
        {
            401: ("unauthenticated",),
            403: ("origin_not_allowed", "role_not_permitted", "not_ticket_owner"),
            404: ("not_found",),
            409: ("ticket_closed", "reply_in_progress", "new_message"),
            422: ("validation_error",),
        },
        description="Only the person who has the ticket. No mail is sent; a later mail of the buyer"
        " opens a new ticket.",
    ),
    "reply_target": Operation(
        "Where an own reply goes",
        m.ReplyTarget,
        {401: ("unauthenticated",), 404: ("not_found",), 422: ("validation_error",)},
    ),
    "replies_create": Operation(
        "Send an own reply",
        m.ReleaseResult,
        {
            401: ("unauthenticated",),
            403: ("origin_not_allowed", "role_not_permitted", "not_ticket_owner"),
            404: ("not_found",),
            409: (
                "ticket_closed",
                "no_verified_address",
                "newer_message",
                "reply_exists",
                "draft_not_usable",
            ),
            422: ("validation_error", "reply_text_rejected"),
        },
        description="Only the person who has the ticket. The text and the decision are stored; the"
        " worker checks again and sends, at most once.",
    ),
    "draft_requests_create": Operation(
        "Ask for a draft",
        m.DraftRequest,
        {
            401: ("unauthenticated",),
            403: (
                "origin_not_allowed",
                "role_not_permitted",
                "not_ticket_owner",
                "not_in_public_demo",
            ),
            404: ("not_found",),
            409: (
                "ticket_closed",
                "no_verified_address",
                "draft_in_progress",
                "too_many_drafts",
            ),
            422: ("validation_error",),
        },
        description="Only the person who has the ticket. The worker writes it; nothing is sent.",
    ),
    "draft_requests_get": Operation(
        "A requested draft",
        m.DraftRequest,
        {
            401: ("unauthenticated",),
            403: ("role_not_permitted", "not_ticket_owner"),
            404: ("not_found",),
            422: ("validation_error",),
        },
        description="Only the person who has the ticket.",
    ),
    "sender_checks_create": Operation(
        "Check the sender of a message again",
        m.SenderCheckResult,
        {
            401: ("unauthenticated",),
            403: ("origin_not_allowed", "role_not_permitted", "not_ticket_owner"),
            404: ("not_found",),
            409: ("ticket_closed",),
            422: ("validation_error",),
        },
        description="Only the person who has the ticket. The agent does not start.",
    ),
    "live_status": Operation(
        "Live mode and what it has cost today",
        m.LiveMode,
        {401: ("unauthenticated",)},
    ),
    "live_buyers": Operation(
        "The buyers of the live demo",
        m.LiveBuyerList,
        {401: ("unauthenticated",), 404: ("not_found",)},
        description="404 without live mode.",
    ),
    "live_mails_create": Operation(
        "Write a mail as a buyer",
        m.LiveMailResult,
        {
            401: ("unauthenticated",),
            403: ("origin_not_allowed",),
            404: ("not_found",),
            422: ("validation_error",),
        },
        description="404 without live mode. The mail takes the way of every mail.",
    ),
    "drafts_discard": Operation(
        "Discard a held reply",
        m.DiscardResult,
        {
            401: ("unauthenticated",),
            403: ("origin_not_allowed", "role_not_permitted"),
            404: ("not_found",),
            409: ("already_decided", "stale_draft", "not_held", "not_discardable"),
            422: ("validation_error",),
        },
        roles=RELEASERS,
        description="The reply is never sent; the ticket stays in `human_review`.",
    ),
    "approvals_list": Operation(
        "Approval requests, by status",
        m.ApprovalQueue,
        {
            401: ("unauthenticated",),
            403: ("role_not_permitted",),
            422: ("validation_error",),
        },
        roles=APPROVAL_READERS,
        description="`role` keeps the requests whose key of that role is missing.",
    ),
    "approvals_detail": Operation(
        "One approval request",
        m.ApprovalDetail,
        {
            401: ("unauthenticated",),
            403: ("role_not_permitted",),
            404: ("not_found",),
            422: ("validation_error",),
        },
        roles=APPROVAL_READERS,
    ),
    "approvals_decide": Operation(
        "Decide an approval request",
        m.DecisionResult,
        {
            401: ("unauthenticated",),
            403: (
                "origin_not_allowed",
                "requester_cannot_approve",
                "role_not_permitted",
                "no_missing_key_for_role",
                "distinct_approvers_required",
                "not_in_public_demo",
            ),
            404: ("not_found",),
            409: ("not_pending", "stale_revision", "ticket_not_actionable"),
            422: (
                "validation_error",
                "edit_not_allowed",
                "edit_currency_mismatch",
                "invalid_amount",
                "edit_exceeds_proposed_amount",
                "edit_rejected_by_policy",
                "reply_text_rejected",
            ),
            500: ("mint_failed", "mint_refused"),
        },
        roles=APPROVERS,
        description="Order of the checks: rest-api.md, `Approvals`.",
    ),
}


def docs(operation_id: str) -> dict[str, Any]:
    """The documentation arguments of `APIRouter.get` / `.post` for one operation."""
    op = OPERATIONS[operation_id]
    responses: dict[int, dict[str, Any]] = {
        status: {
            "model": m.ErrorBody,
            "description": f"{STATUS_TEXT[status]}: {', '.join(f'`{c}`' for c in codes)}",
            "x-error-codes": list(codes),
        }
        for status, codes in op.errors.items()
    }
    if op.headers:
        responses[op.status] = {"headers": op.headers}
    file: dict[str, Any] = {}
    if op.media_types:
        schema = {"schema": {"type": "string", "format": "binary"}}
        responses[op.status] = {"content": dict.fromkeys(op.media_types, schema)}
        file = {"response_class": Response}  # else FastAPI documents a JSON answer too
    return {
        "operation_id": operation_id,
        "summary": op.summary,
        "description": op.description or "",
        "status_code": op.status,
        "response_model": op.result,
        "responses": responses,
        "openapi_extra": {"x-roles": list(op.roles or ())},  # empty: public
        **file,
    }


__all__ = ["OPERATIONS", "Operation", "docs"]
