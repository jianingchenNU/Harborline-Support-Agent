import type { Metadata } from "next";
import type { ReactNode } from "react";

import { TicketFrame } from "@/components/tickets/ticket-frame";

export const metadata: Metadata = { title: "Ticket | Harborline Support Agent" };

export default function TicketLayout({ children }: { children: ReactNode }) {
  return <TicketFrame>{children}</TicketFrame>;
}
