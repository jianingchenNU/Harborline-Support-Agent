import type { ApiPath } from "@/api/client";
import type { TicketQueue } from "@/api/types";

export const QUEUES: readonly { queue: TicketQueue | "all"; name: string }[] = [
  { queue: "mine", name: "Mine" },
  { queue: "review", name: "Review" },
  { queue: "specialist", name: "Specialist" },
  { queue: "awaiting_approval", name: "Awaiting approval" },
  { queue: "escalated", name: "Escalated" },
  { queue: "all", name: "All" },
];

export interface TicketFilter {
  queue: TicketQueue | "all";
  flag: string | null;
  cursor: string | null;
}

/** The filter in the page's address; anything unknown falls back to the review queue. */
export function readFilter(search: { get(name: string): string | null }): TicketFilter {
  const wanted = search.get("queue");
  const flag = search.get("flag");
  return {
    queue: QUEUES.find(({ queue }) => queue === wanted)?.queue ?? "review",
    flag: flag !== null && /^[a-z0-9_]{1,64}$/.test(flag) ? flag : null,
    cursor: search.get("cursor") || null,
  };
}

function query({ queue, flag, cursor }: TicketFilter, sendAll: boolean): string {
  const search = new URLSearchParams();
  if (queue !== "all" || sendAll) search.set("queue", queue);
  if (flag !== null) search.set("flag", flag);
  if (cursor !== null) search.set("cursor", cursor);
  const text = search.toString();
  return text === "" ? "" : `?${text}`;
}

export const listPage = (filter: TicketFilter): string => `/tickets${query(filter, true)}`;
export const listPath = (filter: TicketFilter): ApiPath => `/v1/tickets${query(filter, false)}`;

export const ticketPage = (id: string): string => `/tickets/${encodeURIComponent(id)}`;
export const ticketPath = (id: string): ApiPath => `/v1/tickets/${encodeURIComponent(id)}`;

/** The address of a photo, for <img>: the browser sends the session cookie with it. */
export const photoPath = (ticketId: string, attachmentId: string): string =>
  `${ticketPath(ticketId)}/attachments/${encodeURIComponent(attachmentId)}/image`;

/** The id of a ticket or an approval in the page's address: a UUID, or null. */
export function readUuid(value: unknown): string | null {
  return typeof value === "string" && /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value)
    ? value
    : null;
}
