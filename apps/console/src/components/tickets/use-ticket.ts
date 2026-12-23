"use client";

import { useParams } from "next/navigation";

import type { TicketDetail } from "@/api/types";
import { usePolledQuery } from "@/hooks/use-polled-query";
import { readUuid, ticketPath } from "@/lib/ticket-links";

export function useTicketId(): string | null {
  return readUuid(useParams<{ ticketId?: string }>().ticketId);
}

/** The header and the page both use this; it is one request for both. */
export function useTicket(id: string) {
  return usePolledQuery<TicketDetail>(ticketPath(id));
}
