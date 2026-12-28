import { codeWords, plainWords } from "@/lib/format";
import { LABELS } from "@/lib/labels";
import { senderReason } from "@/lib/sender-reasons";

/** Why a ticket or a reply waits or was escalated, in short words. */
const REASONS: Readonly<Record<string, string>> = {
  action_blocked: "The agent may not carry out the action",
  agent_not_actionable: "The agent may not act on this ticket",
  approval_pending: "Another approval is still open",
  approval_rejected: "The approval was rejected",
  approval_rounds_exceeded: "Too many approval rounds",
  auto_reply_or_noise: "An automatic mail",
  autonomy_review: "A person sends the reply",
  bec_suspected: "Suspected payment fraud",
  budget_exceeded: "No money left for the models",
  buyer_message_needs_reply: "The buyer needs a reply",
  classification_schema_error: "The model's answer could not be read",
  conflicting_records: "The records contradict each other",
  content_mismatch: "The content is not what the file name says",
  cross_buyer_sender: "A contact of another buyer wrote",
  decline_review: "A person checks the refusal",
  draft_failed: "The agent could not write a reply",
  erp_unavailable: "The ERP did not answer",
  escalated: "The ticket is escalated",
  escalation_required: "Compliance has to look",
  graph_version_incompatible: "The agent was updated while the ticket waited",
  guard_failed: "The reply failed the output checks",
  guard_unavailable: "The reply could not be checked",
  human_requested: "The buyer asked for a human",
  injection_suspected: "The mail may try to give the agent instructions",
  kb_unavailable: "The knowledge base did not answer",
  legal_or_chargeback: "A legal matter or a chargeback",
  low_confidence: "The agent is not sure what the mail is about",
  mime_not_allowed: "This kind of file is not accepted",
  missing_data: "Data is missing",
  model_unavailable: "The model did not answer",
  needs_info: "The buyer was asked for more information",
  needs_specialist: "The case needs a specialist",
  newer_message: "The buyer wrote again",
  no_grounding: "The knowledge base has no answer",
  parse_error: "The file could not be read",
  payment_account_change: "Asks for a change of payment details",
  payment_details_change: "Asks for a change of payment details",
  reply_rate_limited: "Three automatic replies in 24 hours",
  reply_required: "The buyer needs a reply",
  reply_to_differs: "Answers go to another address",
  reply_uncertain: "The reply may have gone out",
  sanctions_hit: "Sanctions match",
  send_failed: "Sending the reply failed",
  step_budget_exceeded: "The agent stopped after too many steps",
  too_large: "The file is too large",
  too_many: "Too many files",
  taken_over: "A person has taken the ticket",
  ticket_changed: "The ticket changed before the reply was sent",
  unsafe_archive: "The archive is not safe to open",
  unspecified: "No reason was recorded",
  unverified_recipient: "The recipient is not verified",
  unverified_sender: "The sender is not verified",
  verdict_escalate: "The policy asks for compliance",
  verdict_reject: "The policy does not allow it",
};

/** An unknown code is shown as the words it is made of. */
export function reasonText(code: string): string {
  if (Object.hasOwn(REASONS, code)) return REASONS[code] ?? "";
  const flags: Readonly<Record<string, readonly [string, string]>> = LABELS.flag;
  if (Object.hasOwn(flags, code)) return flags[code]?.[0] ?? "";
  return senderReason(code)?.replace(/\.$/, "") ?? codeWords(plainWords(code));
}
