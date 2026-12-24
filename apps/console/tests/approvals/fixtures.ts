import type {
  ApprovalAction,
  ApprovalDecisionRow,
  ApprovalDetail,
  ApprovalQueueItem,
  SignedInUser,
  Verdict,
} from "@/api/types";

import { APPROVAL, sam, TICKET } from "../tickets/fixtures";

// Everything here is made up. The types come from the contract, so a change there shows up here.
export const MESSAGE = "44444444-4444-4444-8444-444444444444"; // of the ticket fixtures
export const DECISION = "77777777-7777-4777-8777-777777777777";

export const fei: SignedInUser = {
  user_id: "88888888-8888-4888-8888-888888888888",
  name: "Fei",
  roles: ["finance"],
};

export function creditNote(amount_minor: number, currency = "EUR"): ApprovalAction {
  return {
    action_type: "issue_credit_note",
    tier: "R3",
    so_no: "SO-2026-01842",
    sop_ordinal: 0,
    payload: {
      so_no: "SO-2026-01842",
      amount: { amount_minor, currency },
      reason_code: "claim_damage",
      claim_id: "CLM-1",
    },
    expected_version: "7",
    approval_version: "7",
    payload_hash: "0".repeat(64),
    idempotency_key: "key-1",
    rationale: "CLM-01: issue_credit_note for SO-2026-01842",
  };
}

export function verdict(over: Partial<Verdict> = {}): Verdict {
  return {
    policy_id: "claims",
    policy_version: "2026-12-01",
    decision: "needs_approval",
    approvers: ["supervisor"],
    approval_level: "supervisor",
    rule_ids: ["CLM-SUPERVISOR-USD2000"],
    computed: {
      eligible_amount: { amount_minor: 115000, currency: "EUR" },
      days_since_delivery: 3,
      within_window: true,
      fx_rate: "1.08",
    },
    reasons: ["Above the automatic band"],
    resolution: "credit_note",
    ask_for: [],
    ...over,
  };
}

export function decisionRow(over: Partial<ApprovalDecisionRow> = {}): ApprovalDecisionRow {
  return {
    id: DECISION,
    revision: 1,
    user_id: fei.user_id,
    user_name: fei.name,
    decision: "approve",
    role_key: "finance",
    edited_action: null,
    policy_version: null,
    comment: "",
    at: "2026-12-08T10:42:00Z",
    replaces_decision_id: null,
    ...over,
  };
}

/** One credit note of EUR 1,150.00 that needs a supervisor. */
export function request(over: Partial<ApprovalDetail> = {}): ApprovalDetail {
  return {
    id: APPROVAL,
    ticket_id: TICKET,
    ticket_no: 1042,
    message_id: MESSAGE,
    round: 0,
    tier: "R3",
    status: "awaiting_approval",
    closure_reason: null,
    revision: 1,
    approvers_required: ["supervisor"],
    keys_given: [],
    keys_missing: ["supervisor"],
    assigned_to: "pool:supervisor",
    requested_at: "2026-12-08T09:03:00Z",
    due_at: "2026-12-08T17:00:00Z",
    overdue: false,
    decided_at: null,
    ticket_flags: [],
    effect: "Step 2 of 2: issues a credit note of EUR 1,150.00.",
    actions: [creditNote(115000)],
    proposed_actions: [creditNote(115000)],
    verdicts: [verdict()],
    decisions: [],
    draft_reply: {
      draft_id: "22222222-2222-4222-8222-222222222222",
      version: 1,
      kind: "reply",
      language: "en",
      subject: "Re: Broken cups",
      body_text: "We credit EUR 1,150.00.",
      status: "ready",
      findings: [],
      citations: [],
    },
    photos: [],
    ...over,
  };
}

/** The same request after Fei gave the finance key of two. */
export function halfApproved(over: Partial<ApprovalDetail> = {}): ApprovalDetail {
  return request({
    approvers_required: ["finance", "supervisor"],
    keys_given: ["finance"],
    keys_missing: ["supervisor"],
    decisions: [decisionRow()],
    ...over,
  });
}

export function queueItem(over: Partial<ApprovalQueueItem> = {}): ApprovalQueueItem {
  return {
    id: APPROVAL,
    ticket_id: TICKET,
    ticket_no: 1042,
    round: 0,
    tier: "R3",
    revision: 1,
    approvers_required: ["supervisor"],
    keys_given: [],
    keys_missing: ["supervisor"],
    assigned_to: "pool:supervisor",
    due_at: "2026-12-08T17:00:00Z",
    overdue: false,
    status: "awaiting_approval",
    ticket_flags: [],
    ...over,
  };
}

export { sam };
