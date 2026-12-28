import type { HeldReply, ReleaseBlock } from "@/api/types";
import { reasonText } from "@/lib/reasons";

/** The only reasons a person may ever release (m7-plan §3.1); every other one stays held. */
const RELEASABLE = new Set(["autonomy_review", "decline_review", "reply_rate_limited"]);

const TEXTS: Readonly<Record<string, string>> = {
  autonomy_review: "At this autonomy level a person sends the reply.",
  decline_review: "The requested action was rejected, so a person checks the reply.",
  reply_rate_limited:
    "This address has had three automatic replies in 24 hours, so a person decides about this one.",
  injection_suspected: "The buyer's message may try to give the agent instructions.",
  unverified_sender: "The sender is not verified.",
  unverified_recipient: "The address of the recipient is not verified.",
  guard_failed: "The text failed the output checks.",
  guard_unavailable: "The text could not be checked.",
  budget_exceeded: "There was no money left to check the text.",
  escalated: "The ticket is escalated, so a person owns it.",
  human_requested: "The buyer asked for a human.",
  taken_over: "A person has taken the ticket over.",
  conflicting_records: "The records contradict each other, so a person has to look.",
  missing_data: "Data is missing, so a person has to look.",
  needs_specialist: "The case needs a specialist.",
  send_failed: "Sending failed, and the reply may have gone out.",
  reply_uncertain: "The reply may already have gone out.",
  newer_message: "The buyer wrote again before the released reply was sent.",
  ticket_changed: "The ticket changed before the released reply was sent.",
};

export function holdReasonText(reason: unknown): string {
  if (typeof reason !== "string") return "The service gave no reason.";
  return Object.hasOwn(TEXTS, reason) ? (TEXTS[reason] ?? "") : `${reasonText(reason)}.`;
}

export type ReleaseOffer =
  | { kind: "open" }
  /** The reason may pass or can be released later: the button is there but disabled. */
  | { kind: "blocked"; why: string }
  /** No release of this reply is ever offered. */
  | { kind: "never"; why: string };

/** An unknown reason is never released: the console fails closed, as the API does. */
export function releaseOffer(held: HeldReply): ReleaseOffer {
  const block: ReleaseBlock | null = held.release_blocked_by;
  const reasons = [held.reason, ...(block?.code === "not_releasable" ? [block.reason] : [])];
  const never = reasons.find((reason) => reason === null || !RELEASABLE.has(reason));
  if (never !== undefined) return { kind: "never", why: holdReasonText(never) };
  if (block === null) {
    return held.to_addr
      ? { kind: "open" }
      : { kind: "blocked", why: "There is no verified address to send it to." };
  }
  switch (block.code) {
    case "newer_message":
      return {
        kind: "blocked",
        why: "The buyer has written again since this reply was drafted, or a message is still being processed.",
      };
    case "not_held":
      return { kind: "blocked", why: "The ticket is not waiting for a person, or has an owner." };
    case "not_releasable":
      return { kind: "blocked", why: holdReasonText(block.reason) };
    default:
      return { kind: "blocked", why: "The service does not allow it now." };
  }
}
