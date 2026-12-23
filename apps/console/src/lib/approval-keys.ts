import type { ApprovalDecisionRow, ApprovalDetail, SignedInUser, TicketDetail } from "@/api/types";

type KeyRole = ApprovalDetail["keys_missing"][number];

export interface Key {
  role: KeyRole;
  /** The decision that gave the key; null when the answer has no row for it. */
  row: ApprovalDecisionRow | null;
}

/** Which keys count comes from the server (`keys_given`); the rows only add who and when. */
export function keysOf(approval: ApprovalDetail): { given: Key[]; lapsed: Key[] } {
  const replaced = new Set(approval.decisions.map((row) => row.replaces_decision_id));
  const withRow = (role: KeyRole): Key => ({
    role,
    row:
      approval.decisions.findLast(
        (row) =>
          row.revision === approval.revision && row.role_key === role && !replaced.has(row.id),
      ) ?? null,
  });
  return {
    given: approval.keys_given.map(withRow),
    lapsed: approval.keys_missing.map(withRow).filter(({ row }) => row !== null),
  };
}

export interface Offer {
  approve: boolean;
  /** Changing the amount, rejecting and taking over: for any role the request needs. */
  change: boolean;
  /** Why something is not offered. */
  note: string | null;
}

/** What this person is offered. The server checks every decision again and has the last word. */
export function offerFor(
  user: SignedInUser,
  approval: ApprovalDetail,
  ticket: TicketDetail | undefined,
): Offer {
  const nothing = (note: string): Offer => ({ approve: false, change: false, note });
  const holds = (roles: readonly KeyRole[]) => roles.some((role) => user.roles.includes(role));
  const mine = approval.decisions.filter((row) => row.user_id === user.user_id);

  if (
    ticket?.assignee?.user_id === user.user_id ||
    mine.some(({ decision }) => decision === "takeover")
  ) {
    return nothing("You took this ticket over, so you cannot approve.");
  }
  if (approval.status !== "awaiting_approval") {
    return nothing("This request is not waiting for a decision.");
  }
  if (!holds(["supervisor", "finance"])) {
    return nothing("Your role may read this request but not decide it.");
  }
  if (!holds(approval.approvers_required))
    return nothing("This request needs no key of your role.");
  const readable = approval.actions.every(
    ({ payload }) => !payload.amount || Number.isSafeInteger(payload.amount.amount_minor),
  );
  if (!readable) {
    const note = "An amount of this request cannot be read, so it cannot be approved here.";
    return { approve: false, change: true, note };
  }
  if (mine.some((row) => row.revision === approval.revision && row.role_key !== null)) {
    const note = "You have given a key. A different person must give the next one.";
    return { approve: false, change: true, note };
  }
  if (!holds(approval.keys_missing)) {
    return { approve: false, change: true, note: "The key of your role has been given." };
  }
  return { approve: true, change: true, note: null };
}

/**
 * What the person is looking at, for useDecision. The API compares the revision only; the draft
 * reply and the ticket's flags can change without a new one, so they lock the form too.
 */
export function reviewedVersion(approval: ApprovalDetail): string {
  const draft = approval.draft_reply?.draft_id ?? null;
  return JSON.stringify([approval.revision, draft, [...approval.ticket_flags].sort()]);
}

export function revisionOf(version: string | number): number {
  return (JSON.parse(String(version)) as [number])[0];
}
