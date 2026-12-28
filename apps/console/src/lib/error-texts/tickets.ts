import type { ErrorTexts } from "@/lib/error-texts/kinds";
import { holdReasonText } from "@/lib/hold-reasons";

/** Codes of release and discard; the general codes are in src/lib/error-text.ts. */
export const TICKET_ERRORS: ErrorTexts = {
  already_decided: ({ status }) => {
    if (status === "released") return "This reply has already been released.";
    if (status === "discarded") return "This reply has already been discarded.";
    return "This reply has already been decided.";
  },
  draft_in_progress: "A draft is already being written for this ticket.",
  draft_not_usable:
    "The draft does not belong to this message. Empty the text field and write the reply again.",
  new_message: "A new message arrived on this ticket.",
  newer_message:
    "The buyer has written again since this reply was drafted, or a message is still being processed.",
  no_verified_address:
    "There is no registered address to send it to: no message of a verified contact of the buyer.",
  not_discardable: ({ reason }) => `This reply cannot be discarded. ${holdReasonText(reason)}`,
  not_held: "This reply is no longer waiting for a person.",
  not_releasable: ({ reason }) => `This reply cannot be released. ${holdReasonText(reason)}`,
  not_ticket_owner: "Only the person who has taken the ticket can do this.",
  reply_exists: "This reply was already stored with another text, or it was held back.",
  reply_in_progress:
    "A reply of this ticket is still on its way. Wait until it is sent, or release it again.",
  stale_draft: "There is a newer draft of this reply.",
  too_many_drafts: "No more drafts can be asked for on this ticket.",
  ticket_closed: "The ticket is closed.",
};
