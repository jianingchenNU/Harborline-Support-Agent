import type {
  SignedInUser,
  TicketApproval,
  TicketDetail,
  TicketDraft,
  TicketEventItem,
  TicketMessage,
  TicketSummary,
} from "@/api/types";

// Everything here is made up. The types come from the contract, so a change there shows up here.
export const TICKET = "11111111-1111-4111-8111-111111111111";
export const DRAFT = "22222222-2222-4222-8222-222222222222";
export const NEXT_DRAFT = "22222222-2222-4222-8222-222222222223";
export const APPROVAL = "33333333-3333-4333-8333-333333333333";
const MESSAGE = "44444444-4444-4444-8444-444444444444";

export const lee: SignedInUser = {
  user_id: "55555555-5555-4555-8555-555555555555",
  name: "Lee",
  roles: ["specialist"],
};
export const sam: SignedInUser = {
  user_id: "66666666-6666-4666-8666-666666666666",
  name: "Sam",
  roles: ["supervisor"],
};

export function summary(over: Partial<TicketSummary> = {}): TicketSummary {
  return {
    id: TICKET,
    ticket_no: 1042,
    status: "human_review",
    status_reason: "autonomy_review",
    flags: [],
    priority: "normal",
    primary_intent: "damage_claim",
    assignee: null,
    sla_due_at: "2026-12-08T16:00:00Z",
    overdue: false,
    has_held_reply: true,
    new_message: false,
    waits_for: "held_reply",
    created_at: "2026-12-08T09:00:00Z",
    updated_at: "2026-12-08T09:05:00Z",
    ...over,
  };
}

export function message(over: Partial<TicketMessage> = {}): TicketMessage {
  return {
    id: MESSAGE,
    direction: "inbound",
    channel: "email",
    from_addr: "buyer@example.com",
    to_addrs: ["support@example.net"],
    subject: "Broken cups",
    body_text: "Twelve cups arrived broken.",
    body_en: null,
    translated: false,
    language: "en",
    received_at: "2026-12-08T09:00:00Z",
    processed_at: "2026-12-08T09:05:00Z",
    sender_verified: true,
    from_ticket_buyer: true,
    verification_reasons: [],
    classification: null,
    attachments: [],
    ...over,
  };
}

export function draft(over: Partial<TicketDraft> = {}): TicketDraft {
  return {
    id: DRAFT,
    message_id: MESSAGE,
    version: 1,
    kind: "reply",
    status: "held",
    language: "en",
    subject: "Re: Broken cups",
    body_text: "We are sorry about the cups.",
    author: { type: "agent", user_id: null, name: null },
    created_at: "2026-12-08T09:04:00Z",
    findings: [],
    citations: [],
    delivery: null,
    ...over,
  };
}

export function approval(over: Partial<TicketApproval> = {}): TicketApproval {
  return {
    id: APPROVAL,
    message_id: MESSAGE,
    round: 0,
    tier: "R2",
    status: "awaiting_approval",
    closure_reason: null,
    revision: 1,
    action_types: ["issue_credit_note"],
    approvers_required: ["supervisor"],
    keys_given: [],
    keys_missing: ["supervisor"],
    requested_at: "2026-12-08T09:03:00Z",
    due_at: "2026-12-08T17:00:00Z",
    overdue: false,
    decided_at: null,
    ...over,
  };
}

/** A ticket whose reply is held; `held: null` for one without. */
export function detail(
  over: Partial<TicketDetail> = {},
  held: Partial<NonNullable<TicketDetail["held_reply"]>> | null = {},
): TicketDetail {
  return {
    ...summary(),
    read_at: "2026-12-08T10:00:00Z",
    language: "en",
    buyer_name: null,
    buyer_id: "1001",
    escalated_to: null,
    messages: [message()],
    drafts: [draft()],
    has_held_reply: held !== null,
    held_reply:
      held === null
        ? null
        : {
            draft_id: DRAFT,
            message_id: MESSAGE,
            reason: "autonomy_review",
            held_at: "2026-12-08T09:05:00Z",
            to_addr: "buyer@example.com",
            release_blocked_by: null,
            can_discard: true,
            ...held,
          },
    approvals: [],
    executed_actions: [],
    case_files: { count: 0, items: null },
    ...over,
  };
}

export function event(id: number, over: Partial<TicketEventItem> = {}): TicketEventItem {
  return {
    id,
    type: "draft.held",
    actor: { type: "system", user_id: null, name: null },
    at: "2026-12-08T09:05:00Z",
    payload: {},
    policy_version: null,
    trace_id: null,
    trace_url: null,
    ...over,
  };
}
