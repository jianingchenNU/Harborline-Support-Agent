import { ApiError } from "@/api/client";
import { APPROVAL_ERRORS } from "@/lib/error-texts/approvals";
import { codeWords } from "@/lib/format";
import type { ErrorTexts } from "@/lib/error-texts/kinds";
import { TICKET_ERRORS } from "@/lib/error-texts/tickets";

/** Codes that more than one area can get. Each area has its own file in src/lib/error-texts. */
const GENERAL: ErrorTexts = {
  invalid_path: "This address is not valid.",
  demo_not_ready: "The demo is starting again. Try again in a minute.",
  not_found: "This does not exist.",
  not_in_public_demo:
    "This has no recorded answer, so the public demo refuses it. It works in the local demo.",
  origin_not_allowed:
    "The service refused the request because of where it came from. Open the console at its own address and try again.",
  role_not_permitted: "Your role does not permit this.",
  too_many_requests: "Too many requests from your address. Wait a minute and try again.",
  unauthenticated: "You are signed out. Sign in again.",
  validation_error: "The service did not accept the input.",
};

const TEXTS: ErrorTexts = { ...APPROVAL_ERRORS, ...TICKET_ERRORS, ...GENERAL };

/** What a person reads for a failed request. Never shows text from the answer, only its code. */
export function errorText(error: unknown): string {
  if (!(error instanceof ApiError)) return "Something went wrong in the console.";
  const text = Object.hasOwn(TEXTS, error.code) ? TEXTS[error.code] : undefined;
  if (text !== undefined) return typeof text === "string" ? text : text(error.details);
  if (error.status === 0) return "The service did not answer.";
  if (error.status >= 500) return "The service has a problem.";
  if (error.status === 403) return "You may not do this.";
  if (error.status === 404) return "This does not exist.";
  return `The service refused the request (${codeWords(error.code)}).`;
}
