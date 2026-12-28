"""What the audit trail shows of an event's payload (rest-api.md, "What the audit trail shows").

An allowlist per event type: a key that is not here is never returned, and a type that is not
here is shown without details. A unit test holds this table against rest-api.md.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from common.tickets.service import TICKET_LINKED

_KEY = "approval_id user_id"
_ATTACHMENT = "message_id filename mime size"
_HOLDING = "ticket_id outbound_id"

_SHOWN = {
    "action.executed": "approval_id round action_index action_type entity_id idempotency_key"
    " outcome error_type code result_ids",
    "agent.not_actionable": "message_id round mode",
    "approval.approved": f"{_KEY} approver_ids approver_roles revision",
    "approval.approvers_widened": f"{_KEY} added approvers_required",
    "approval.decided": f"{_KEY} decision role_key revision keys_given keys_missing action_index"
    " amount_from amount_to reply_edited",
    "approval.key_invalidated": f"{_KEY} decision_id role_key cause",
    "approval.reassigned": "approval_id from to",
    "approval.rejected": _KEY,
    "approval.reminder_sent": "approval_id assigned_to",
    "approval.requested": "approval_id message_id round action_types entity_ids idempotency_keys"
    " approvers_required tier due_at",
    "approval.revalidated": "approval_id round outcome reason versions version decision policy_id"
    " policy_version rule_ids",
    "approval.rounds_exceeded": "message_id round mode",
    "approval.taken_over": _KEY,
    "approval.voided": "approval_id reason",
    "attachment.extraction_failed": f"{_ATTACHMENT} attachment_id reason",
    "attachment.quarantined": f"{_ATTACHMENT} reason",
    "attachment.vision_failed": f"{_ATTACHMENT} error",
    "draft.created": "message_id draft_id version kind language coverage",
    "draft.discarded": "draft_id reason",
    "draft.held": "draft_id reason",
    "draft.not_covered": "message_id coverage",
    "draft.requested": "request_id message_id",
    "message.auto_ignored": "message_id reason",
    "message.classified": "message_id prompt prompt_version model",
    "message.holding_reply_failed": f"{_HOLDING} template_version reason",
    "message.holding_reply_sent": f"{_HOLDING} template_version",
    "message.holding_reply_uncertain": _HOLDING,
    "message.moved": "message_id to_ticket_id",
    "message.normalized": "message_id language attachments quarantined has_working_text",
    "message.received": "message_id rfc_message_id threaded_by",
    "message.reply_uncertain": "draft_id outbound_id",
    "reply.failed": "draft_id outbound_id reason",
    "reply.written": "draft_id message_id confirmed_amounts suggestion_id",
    "reply.released": "draft_id reason edited previous_draft_id confirmed_amounts",
    "reply.sent": "draft_id outbound_id message_id",
    "risk_gate.decided": "message_id action_type entity_id idempotency_key outcome approvers"
    " reasons review_reason",
    "sender.checked_again": "message_id verified reasons",
    "sender.identified": "message_id verified reasons",
    "sop.action_proposed": "message_id sop_id action_type entity_id payload_hash idempotency_key"
    " expected_version",
    "sop.proposal_invalid": "message_id sop_id action_type",
    "sop.proposal_repeated": "message_id action_type entity_id idempotency_key",
    "sop.started": "message_id sop_id sop_version subtask",
    "sop.tool_not_allowed": "message_id sop_id tool",
    "sop.verdict": "message_id sop_id policy_id policy_version decision rule_ids approvers ask_for",
    "ticket.created": "ticket_no",
    "ticket.cross_account_reference": "message_id reason sop_id",
    "ticket.closed": "reason text",
    "ticket.escalated": "message_id to reasons case_file_id watchers open_approvals"
    " priority sla_due_at",
    "ticket.escalation_signal": "message_id reasons",
    "ticket.followup_created": "pool document_type reason",
    "ticket.handoff": "message_id reason pool",
    "ticket.human_requested": "pool",
    "ticket.injection_suspected": "message_id rules classifier",
    TICKET_LINKED: "previous_ticket_id previous_ticket_no",
    "ticket.lookalike_domain": "message_id rule",
    "ticket.lookup_unavailable": "message_id",
    "ticket.priority_raised": "from to message_id sla_due_at_from sla_due_at_to",
    "ticket.processing_stuck": "message_id",
    "ticket.review_requested": "message_id reason",
    "ticket.sanctions_hit": "message_id list_version",
    "ticket.sla_restarted": "message_id sla_due_at_from sla_due_at_to priority",
    "ticket.status_changed": "from to reason message_id",
    "ticket.taken_over": "user_id open_approvals previous_assignee",
    "ticket.triaged": "message_id primary_intent urgency priority sla_business_hours sla_due_at"
    " subtasks",
    "ticket.unverified_reply": "message_id reasons",
    "ticket.unverified_sender": "message_id",
}
SHOWN_KEYS: dict[str, tuple[str, ...]] = {t: tuple(keys.split()) for t, keys in _SHOWN.items()}


def shown_payload(type_: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    return {k: payload[k] for k in SHOWN_KEYS.get(type_, ()) if k in payload}


__all__ = ["SHOWN_KEYS", "shown_payload"]
