"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";

import type { TicketDetail } from "@/api/types";
import { DueText } from "@/components/due-text";
import { Facts } from "@/components/section";
import { ErrorState, LoadingState } from "@/components/states";
import { FlagLabels, StatusLabel } from "@/components/status-label";
import { CloseTicket } from "@/components/tickets/close-ticket";
import { OwnReply } from "@/components/tickets/own-reply";
import { TakeTicket } from "@/components/tickets/take-ticket";
import { AssigneeText, TicketStatus } from "@/components/tickets/ticket-list";
import { useTicket, useTicketId } from "@/components/tickets/use-ticket";
import { UntrustedText } from "@/components/untrusted-text";
import { TimeText } from "@/components/values";
import { cn } from "@/lib/cn";
import { codeWords, languageName } from "@/lib/format";
import { ticketPage } from "@/lib/ticket-links";

/** Head of a ticket with its two tabs. Below it: the ticket itself or its audit trail. */
export function TicketFrame({ children }: { children: ReactNode }) {
  const id = useTicketId();
  if (id === null) return <NoTicket />;
  return (
    <Frame key={id} id={id}>
      {children}
    </Frame>
  );
}

function NoTicket() {
  return (
    <>
      <h1 className="mb-2 text-2xl font-semibold">This ticket does not exist</h1>
      <Link href="/tickets" className="underline underline-offset-4">
        To the tickets
      </Link>
    </>
  );
}

function Frame({ id, children }: { id: string; children: ReactNode }) {
  const { data, error, refetch } = useTicket(id);
  if (error?.status === 404) return <NoTicket />;
  if (data === undefined) {
    return error ? <ErrorState error={error} onRetry={() => void refetch()} /> : <LoadingState />;
  }
  return (
    <div className="grid gap-6">
      {error && (
        <ErrorState
          error={error}
          title="This ticket may be out of date"
          onRetry={() => void refetch()}
        />
      )}
      <Head ticket={data} />
      <Tabs id={id} />
      {children}
    </div>
  );
}

function Head({ ticket }: { ticket: TicketDetail }) {
  return (
    <div className="grid gap-3">
      <h1 className="text-2xl font-semibold">Ticket HL-#{ticket.ticket_no}</h1>
      <TicketStatus ticket={ticket} except={ticket.held_reply?.reason} />
      <FlagLabels flags={ticket.flags} />
      <Facts
        items={[
          ["About", ticket.primary_intent && codeWords(ticket.primary_intent)],
          ["Priority", ticket.priority && <StatusLabel kind="priority" value={ticket.priority} />],
          ["Assigned to", <AssigneeText key="assignee" assignee={ticket.assignee} />],
          ["Escalated to", ticket.escalated_to && codeWords(ticket.escalated_to)],
          ["Due", <DueText key="due" due={ticket.sla_due_at} overdue={ticket.overdue} />],
          ["Language", ticket.language && <UntrustedText text={languageName(ticket.language)} />],
          [
            "Buyer",
            ticket.buyer_id ? (
              <UntrustedText text={ticket.buyer_name ?? ticket.buyer_id} />
            ) : (
              "Not identified"
            ),
          ],
          ["Created", <TimeText key="created" value={ticket.created_at} />],
        ]}
      />
      <TakeTicket ticket={ticket} />
      <div className="flex flex-wrap items-start gap-2">
        <OwnReply ticket={ticket} />
        <CloseTicket ticket={ticket} />
      </div>
    </div>
  );
}

function Tabs({ id }: { id: string }) {
  const pathname = usePathname();
  const page = ticketPage(id);
  return (
    <nav aria-label="Ticket" className="flex gap-4 border-b text-sm">
      {[
        { href: page, name: "Ticket" },
        { href: `${page}/audit`, name: "Audit trail" },
      ].map(({ href, name }) => {
        const here = pathname === href;
        return (
          <Link
            key={href}
            href={href}
            aria-current={here ? "page" : undefined}
            className={cn(
              "border-b-2 border-transparent px-1 py-2",
              here && "border-foreground font-semibold",
            )}
          >
            {name}
          </Link>
        );
      })}
    </nav>
  );
}
