"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";

import type { TicketList as TicketListAnswer, TicketSummary } from "@/api/types";
import { DueText } from "@/components/due-text";
import { EmptyState, ErrorState, LoadingState } from "@/components/states";
import { FlagLabels, StatusLabel } from "@/components/status-label";
import { buttonVariants } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { UntrustedText } from "@/components/untrusted-text";
import { usePolledQuery } from "@/hooks/use-polled-query";
import { cn } from "@/lib/cn";
import { codeWords } from "@/lib/format";
import { labelOf, TICKET_FLAGS } from "@/lib/labels";
import { reasonText } from "@/lib/reasons";
import {
  listPage,
  listPath,
  QUEUES,
  readFilter,
  type TicketFilter,
  ticketPage,
} from "@/lib/ticket-links";

const HUMAN = "human_requested";

/** The ticket list. Queue, flag and page are in the address, so a list can be opened again. */
export function TicketList() {
  const filter = readFilter(useSearchParams());
  const { data } = usePolledQuery<TicketListAnswer>(listPath(filter));
  const counts: Partial<Record<string, number>> = { ...data?.counts };
  return (
    <>
      <h1 className="mb-4 text-2xl font-semibold">Tickets</h1>
      <nav aria-label="Lists" className="mb-4 flex flex-wrap gap-4 border-b text-sm">
        {QUEUES.map(({ queue, name }) => {
          const here = queue === filter.queue;
          return (
            <Link
              key={queue}
              href={listPage({ ...filter, queue, cursor: null })}
              aria-current={here ? "page" : undefined}
              className={cn(
                "border-b-2 border-transparent px-1 py-2",
                here && "border-foreground font-semibold",
              )}
            >
              {counts[queue] === undefined ? name : `${name} (${counts[queue]})`}
            </Link>
          );
        })}
      </nav>
      <FlagFilter filter={filter} />
      <Page key={listPath(filter)} filter={filter} />
    </>
  );
}

function FlagFilter({ filter }: { filter: TicketFilter }) {
  const router = useRouter();
  const known = filter.flag === null || TICKET_FLAGS.includes(filter.flag);
  const flags = known ? TICKET_FLAGS : [...TICKET_FLAGS, filter.flag as string];
  return (
    <p className="mb-4 flex items-center gap-2 text-sm">
      <label htmlFor="flag">Flag</label>
      <select
        id="flag"
        value={filter.flag ?? ""}
        onChange={(event) =>
          router.push(listPage({ ...filter, flag: event.target.value || null, cursor: null }))
        }
        className="h-9 rounded-md border border-input bg-background px-2"
      >
        <option value="">Any or none</option>
        {flags.map((flag) => (
          <option key={flag} value={flag}>
            {labelOf("flag", flag).text}
          </option>
        ))}
      </select>
    </p>
  );
}

function Page({ filter }: { filter: TicketFilter }) {
  const { data, error, refetch } = usePolledQuery<TicketListAnswer>(listPath(filter));
  const first = { ...filter, cursor: null };
  if (data === undefined && error === null) return <LoadingState />;
  return (
    <div className="grid gap-4">
      {error && (
        <ErrorState
          error={error}
          title={data ? "This list may be out of date" : undefined}
          onRetry={() => void refetch()}
        />
      )}
      {data?.items.length === 0 && <EmptyState>{emptyText(filter)}</EmptyState>}
      {data && data.items.length > 0 && <Rows items={data.items} />}
      <nav aria-label="Pages" className="flex gap-2">
        {filter.cursor !== null && (
          <Link href={listPage(first)} className={buttonVariants({ variant: "outline" })}>
            First page
          </Link>
        )}
        {data?.next_cursor && (
          <Link
            href={listPage({ ...filter, cursor: data.next_cursor })}
            className={buttonVariants({ variant: "outline" })}
          >
            Next page
          </Link>
        )}
      </nav>
    </div>
  );
}

function emptyText({ queue, flag, cursor }: TicketFilter): string {
  if (flag !== null) return "No ticket in this list has this flag.";
  if (cursor !== null) return "No more tickets.";
  if (queue === "to_do") {
    return "Nothing needs a person now. The tickets the agent finished are in All.";
  }
  return queue === "mine" ? "You have no tickets." : "There are no tickets yet.";
}

const WAITS_FOR: Readonly<Record<NonNullable<TicketSummary["waits_for"]>, string>> = {
  compliance: "Compliance to take it",
  approval: "An approval",
  specialist: "A specialist to answer",
  held_reply: "A decision on the held reply",
  review: "A person to look at it",
};

/** What happens next, in words, also for a ticket that needs nobody now. */
export function waitsFor({ waits_for, status, assignee }: TicketSummary): string {
  if (waits_for !== null) return WAITS_FOR[waits_for];
  if (status === "resolved" || status === "closed") return "Nothing";
  if (status === "awaiting_customer") return "The buyer";
  return assignee === null ? "The agent" : "The person who has it";
}

function Rows({ items }: { items: readonly TicketSummary[] }) {
  return (
    <Table>
      <TableHeader>
        <TableRow>
          {[
            "Ticket",
            "Waits for",
            "Status",
            "Flags",
            "Priority",
            "About",
            "Assigned to",
            "Due",
          ].map((name) => (
            <TableHead key={name} scope="col">
              {name}
            </TableHead>
          ))}
        </TableRow>
      </TableHeader>
      <TableBody>
        {items.map((ticket) => (
          <TableRow key={ticket.id}>
            <TableCell>
              <Link href={ticketPage(ticket.id)} className="underline underline-offset-4">
                HL-#{ticket.ticket_no}
              </Link>
            </TableCell>
            <TableCell className="whitespace-normal">{waitsFor(ticket)}</TableCell>
            <TableCell className="whitespace-normal">
              <TicketStatus ticket={ticket} />
            </TableCell>
            <TableCell className="whitespace-normal">
              <FlagLabels flags={ticket.flags} />
            </TableCell>
            <TableCell>
              {ticket.priority && <StatusLabel kind="priority" value={ticket.priority} />}
            </TableCell>
            <TableCell className="whitespace-normal">
              {ticket.primary_intent && codeWords(ticket.primary_intent)}
            </TableCell>
            <TableCell>
              <AssigneeText assignee={ticket.assignee} />
            </TableCell>
            <TableCell>
              <DueText due={ticket.sla_due_at} overdue={ticket.overdue} />
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

/**
 * Why the ticket waits. A buyer who asks for a human comes first; the reason the ticket already had
 * stays beside it (the API keeps the request as a flag then).
 */
function reasonsOf({ status, status_reason, flags }: TicketSummary): string[] {
  const asked = flags.includes(HUMAN) && status !== "resolved" && status !== "closed";
  const older = status_reason !== null && status_reason !== HUMAN ? [status_reason] : [];
  return asked || status_reason === HUMAN ? [HUMAN, ...older] : older;
}

/**
 * Status, its reasons in words, and the marks for a new message and a held reply. A reason is
 * shown once: not here when a flag beside it says it, or when the page explains it elsewhere
 * (`except`).
 */
export function TicketStatus({ ticket, except }: { ticket: TicketSummary; except?: string }) {
  const reasons = reasonsOf(ticket).filter(
    (reason) => reason !== except && !ticket.flags.includes(reason),
  );
  return (
    <span className="flex flex-wrap items-center gap-1">
      <StatusLabel kind="ticket" value={ticket.status} />
      {reasons.map((reason, index) => (
        <span key={reason}>
          <span className={index === 0 ? "sr-only" : undefined}>
            {index === 0 ? "reason: " : "also: "}
          </span>
          <UntrustedText text={reasonText(reason)} />
        </span>
      ))}
      {ticket.new_message && <StatusLabel kind="flag" value="new_message" />}
      {ticket.has_held_reply && <StatusLabel kind="flag" value="reply_held" />}
    </span>
  );
}

export function AssigneeText({ assignee }: { assignee: TicketSummary["assignee"] }) {
  if (assignee === null) return <span className="text-muted-foreground">Nobody</span>;
  return assignee.name === null ? "Unknown user" : <UntrustedText text={assignee.name} />;
}
