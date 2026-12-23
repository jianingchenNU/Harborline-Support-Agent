import { ApiError } from "@/api/client";

const TEXTS: Readonly<Record<string, string>> = {
  ticket_not_actionable: "This ticket is held back, so nothing can be decided on it.",
  not_found: "This does not exist.",
  not_held: "This reply is no longer held.",
  not_pending: "This request is no longer waiting for a decision.",
  not_releasable: "This reply cannot be released.",
  newer_message: "The buyer has written again since this reply was drafted.",
  role_not_permitted: "Your role does not permit this.",
  stale_draft: "There is a newer draft.",
  stale_revision: "The request was changed.",
  validation_error: "The service did not accept the input.",
};

/** What a person reads for a failed request. Never shows text from the answer, only its code. */
export function errorText(error: unknown): string {
  if (!(error instanceof ApiError)) return "Something went wrong in the console.";
  if (Object.hasOwn(TEXTS, error.code)) return TEXTS[error.code] ?? "";
  if (error.status === 0) return "The service did not answer.";
  if (error.status >= 500) return "The service has a problem.";
  if (error.status === 403) return "You may not do this.";
  if (error.status === 404) return "This does not exist.";
  return `The service refused the request (${error.code}).`;
}
