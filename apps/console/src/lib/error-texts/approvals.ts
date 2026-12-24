import type { ErrorTexts } from "@/lib/error-texts/kinds";

/** Codes of the approval operations; the general codes are in src/lib/error-text.ts. */
export const APPROVAL_ERRORS: ErrorTexts = {
  distinct_approvers_required:
    "You have already given a key. A different person must give the next one.",
  edit_currency_mismatch: "The currency of an amount cannot be changed.",
  edit_exceeds_proposed_amount: "The amount is higher than the proposed amount.",
  edit_not_allowed: "This cannot be changed at this step.",
  edit_rejected_by_policy: ({ rule_ids }) =>
    `The policy does not allow this amount.${ruleText(rule_ids)}`,
  invalid_amount: "The amount must be more than zero.",
  mint_failed: "The approval could not be signed.",
  mint_refused: "The service refused to sign the approval.",
  no_missing_key_for_role: "No key of your role is missing on this request.",
  not_pending: "This request is no longer waiting for a decision.",
  reply_text_rejected:
    "The reply cannot be sent with this text. See what was found below the text.",
  requester_cannot_approve:
    "You took this ticket over or asked for this approval, so you cannot approve.",
  stale_revision: "The request was changed.",
  ticket_not_actionable: "This ticket is held back, so nothing can be decided on it.",
};

/** Rule ids only: anything else in the answer is left out. */
function ruleText(value: unknown): string {
  const ids = Array.isArray(value) ? value : [];
  const rules = ids.filter((id) => typeof id === "string" && /^[A-Z0-9_-]{1,64}$/.test(id));
  return rules.length > 0 ? ` Rules: ${rules.join(", ")}.` : "";
}
