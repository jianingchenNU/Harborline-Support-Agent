import type { Money } from "@/api/types";

/** What a person typed for the buyer, and the promised amounts the person confirmed. */
export interface ReplyInput {
  text: string;
  confirmed: Money[];
}

const MARK = "\n--\n";

/** The text of a stored reply and the signature under it, which code writes and nobody edits. */
export function splitSignature(body: string): { text: string; signature: string | null } {
  const at = body.lastIndexOf(MARK);
  if (at < 0) return { text: body, signature: null };
  return { text: body.slice(0, at).trimEnd(), signature: body.slice(at + MARK.length) };
}

/** The part of a request that carries a changed text; empty when nothing was changed. */
export function changedText(stored: string | undefined, input: ReplyInput) {
  if (stored === undefined || input.text.trim() === splitSignature(stored).text.trim()) return {};
  return {
    reply_text: input.text,
    ...(input.confirmed.length > 0 && { confirmed_amounts: input.confirmed }),
  };
}
