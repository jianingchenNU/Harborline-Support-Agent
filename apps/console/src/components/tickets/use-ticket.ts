"use client";

import { useParams } from "next/navigation";

import type { TicketDetail } from "@/api/types";
import { usePolledQuery } from "@/hooks/use-polled-query";
import { readTicketId, ticketPath } from "@/lib/ticket-links";

export function useTicketId(): string | null {
  return readTicketId(useParams<{ ticketId?: string }>().ticketId);
}

/** The header and the page both use this; it is one request for both. */
export function useTicket(id: string) {
  return usePolledQuery<TicketDetail>(ticketPath(id));
}
