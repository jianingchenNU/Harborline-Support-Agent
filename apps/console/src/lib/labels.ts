export type Tone = "neutral" | "waiting" | "good" | "warning" | "stop";

type Labels = Readonly<Record<string, readonly [text: string, tone: Tone]>>;

export const LABELS = {
  ticket: {
    new: ["New", "neutral"],
    triaged: ["Triaged", "neutral"],
    in_progress: ["In progress", "neutral"],
    awaiting_approval: ["Awaiting approval", "waiting"],
    awaiting_customer: ["Awaiting customer", "waiting"],
    human_review: ["Human review", "waiting"],
    escalated: ["Escalated", "warning"],
    reopened: ["Reopened", "warning"],
    resolved: ["Resolved", "good"],
    closed: ["Closed", "neutral"],
  },
  approval: {
    awaiting_approval: ["Awaiting approval", "waiting"],
    approved: ["Approved", "good"],
    consumed: ["Approved and carried out", "good"],
    rejected: ["Rejected", "stop"],
    taken_over: ["Taken over", "neutral"],
    voided: ["Voided", "neutral"],
    expired: ["Expired", "warning"],
  },
  draft: {
    ready: ["Ready", "neutral"],
    held: ["Held", "waiting"],
    approved: ["Approved", "good"],
    released: ["Released", "good"],
    discarded: ["Discarded", "stop"],
    superseded: ["Replaced by a newer draft", "neutral"],
  },
  flag: {
    bec_suspected: ["Suspected payment fraud", "stop"],
    injection_suspected: ["Suspected injection", "stop"],
    sanctions_hit: ["Sanctions match", "stop"],
    cross_account_reference: ["Refers to another account", "warning"],
    escalation_signal: ["Escalation signal", "warning"],
    holding_reply_uncertain: ["Holding reply may have been sent", "warning"],
    human_requested: ["Buyer asked for a human", "warning"],
    lookalike_domain: ["Look-alike domain", "stop"],
    reply_uncertain: ["Reply may have been sent", "warning"],
    unverified_reply: ["Reply from an unverified sender", "warning"],
    unverified_sender: ["Unverified sender", "warning"],
    write_unconfirmed: ["Change not confirmed", "warning"],
    attachment_quarantined: ["Attachment quarantined", "warning"],
    lookup_unavailable: ["Lookup unavailable", "warning"],
    processing_stuck: ["Processing stuck", "warning"],
    review_requested: ["Review requested", "waiting"],
    tool_not_allowed: ["Tool not allowed", "warning"],
    overdue: ["Overdue", "warning"],
    example: ["Example, no agent run", "neutral"],
  },
} as const satisfies Record<string, Labels>;

export type LabelKind = keyof typeof LABELS;

/** A value this file does not know is shown as the API sent it, never hidden. */
export function labelOf(kind: LabelKind, value: string): { text: string; tone: Tone } {
  const labels: Labels = LABELS[kind];
  const known = Object.hasOwn(labels, value) ? labels[value] : undefined;
  return known ? { text: known[0], tone: known[1] } : { text: value, tone: "neutral" };
}
