import type { Metadata } from "next";

import { TicketList } from "@/components/tickets/ticket-list";

export const metadata: Metadata = { title: "Tickets | Harborline Support Agent" };

/** The first page after the sign-in: the list "To do". */
export default function StartPage() {
  return <TicketList />;
}
