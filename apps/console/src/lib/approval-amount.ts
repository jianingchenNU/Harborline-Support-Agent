import type { ApprovalAction, ApprovalDetail, Money } from "@/api/types";
import { formatMoney } from "@/lib/format";

/** An action whose amount a person may lower; the server checks every point again. */
export interface EditableAmount {
  index: number;
  action: ApprovalAction;
  /** The amount the request has now, perhaps edited before. */
  current: Money;
  /** What the agent proposed: the upper limit, also after an edit. */
  proposed: Money;
}

export function editableAmounts(approval: ApprovalDetail): EditableAmount[] {
  return approval.actions.flatMap((action, index) => {
    const current = action.payload.amount;
    const proposed = approval.proposed_actions[index]?.payload.amount;
    const movesMoney =
      action.action_type === "issue_credit_note" || action.action_type === "issue_refund";
    if (!movesMoney || !current || !proposed || !approval.verdicts[index]) return [];
    const readable = [current, proposed].every(({ amount_minor }) =>
      Number.isSafeInteger(amount_minor),
    );
    if (!readable || current.currency !== proposed.currency) return [];
    if (decimalsOf(proposed.currency) === undefined) return [];
    return [{ index, action, current, proposed }];
  });
}

/** Read off formatMoney, so that typing and showing an amount never use two tables. */
export function decimalsOf(currency: string): number | undefined {
  const start = `${currency} `;
  const zero = formatMoney({ amount_minor: 0, currency });
  if (!zero.startsWith(start)) return undefined;
  return zero.slice(start.length).split(".")[1]?.length ?? 0;
}

export type ParsedAmount = { amount: Money } | { problem: string };

/**
 * A typed decimal as integer minor units, exactly: digits are moved as text, nothing is rounded
 * and nothing is guessed. A comma is refused, because "1,150" is two different amounts depending
 * on the reader.
 */
export function parseAmount(
  typed: string,
  { current, proposed }: Pick<EditableAmount, "current" | "proposed">,
): ParsedAmount {
  const { currency } = proposed;
  const decimals = decimalsOf(currency);
  if (decimals === undefined) return { problem: `Amounts in ${currency} cannot be changed here.` };
  const text = typed.trim();
  if (text === "") return { problem: "Enter an amount." };
  const match = /^([0-9]+)(?:\.([0-9]+))?$/.exec(text);
  if (match === null) {
    return { problem: "Use digits only, a full stop before the decimals and no other separator." };
  }
  const [, whole = "", fraction = ""] = match;
  if (fraction.length > decimals) {
    const allowed = decimals === 0 ? "no" : `at most ${decimals}`;
    return { problem: `Amounts in ${currency} have ${allowed} decimals.` };
  }
  const minor = BigInt(whole + fraction.padEnd(decimals, "0"));
  if (minor === 0n) return { problem: "The amount must be more than zero." };
  if (minor > BigInt(proposed.amount_minor)) {
    return { problem: `The amount may be at most ${formatMoney(proposed)}, as proposed.` };
  }
  if (minor === BigInt(current.amount_minor)) {
    return { problem: `The amount is already ${formatMoney(current)}. Approve it instead.` };
  }
  return { amount: { amount_minor: Number(minor), currency } };
}
