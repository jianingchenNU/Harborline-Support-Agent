import type { Metadata } from "next";

import { TicketList } from "@/components/tickets/ticket-list";

export const metadata: Metadata = { title: "Tickets | Harborline Support Agent" };

export default function TicketsPage() {
  return <TicketList />;
}
