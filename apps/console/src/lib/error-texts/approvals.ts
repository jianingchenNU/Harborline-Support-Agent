import type { ErrorTexts } from "@/lib/error-texts/kinds";

/** Codes of the approval operations. This file belongs to the approval screens. */
export const APPROVAL_ERRORS: ErrorTexts = {
  not_pending: "This request is no longer waiting for a decision.",
  stale_revision: "The request was changed.",
  ticket_not_actionable: "This ticket is held back, so nothing can be decided on it.",
};
