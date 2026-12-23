"use client";

import Link from "next/link";

import type { ApprovalQueue as ApprovalQueueAnswer, ApprovalQueueItem } from "@/api/types";
import { EmptyState, ErrorState, LoadingState } from "@/components/states";
import { FlagLabels } from "@/components/status-label";
import { DueText } from "@/components/tickets/ticket-list";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { usePolledQuery } from "@/hooks/use-polled-query";

const LIMIT = 500; // of the API; there is no next page

/** Every request that waits for a decision, in the order of the API: the earliest due first. */
export function ApprovalQueue() {
  const { data, error, refetch } = usePolledQuery<ApprovalQueueAnswer>("/v1/approvals");
  return (
    <div className="grid gap-4">
      <h1 className="text-2xl font-semibold">Approvals</h1>
      {data === undefined && error === null && <LoadingState />}
      {error && (
        <ErrorState
          error={error}
          title={data ? "This list may be out of date" : undefined}
          onRetry={() => void refetch()}
        />
      )}
      {data?.items.length === 0 && <EmptyState>Nothing is waiting for a decision</EmptyState>}
      {data && data.items.length > 0 && <Rows items={data.items} />}
      {data && data.items.length >= LIMIT && (
        <p className="text-sm">Only the {LIMIT} requests that are due first are shown.</p>
      )}
    </div>
  );
}

function Rows({ items }: { items: readonly ApprovalQueueItem[] }) {
  return (
    <Table>
      <TableHeader>
        <TableRow>
          {["Ticket", "Risk tier", "Keys given", "Keys missing", "Due", "Flags"].map((name) => (
            <TableHead key={name} scope="col">
              {name}
            </TableHead>
          ))}
        </TableRow>
      </TableHeader>
      <TableBody>
        {items.map((item) => (
          <TableRow key={item.id}>
            <TableCell>
              <Link
                href={`/approvals/${encodeURIComponent(item.id)}`}
                className="underline underline-offset-4"
              >
                HL-#{item.ticket_no}
              </Link>
            </TableCell>
            <TableCell>{item.tier}</TableCell>
            <TableCell>{item.keys_given.join(", ") || "none"}</TableCell>
            <TableCell>{item.keys_missing.join(", ") || "none"}</TableCell>
            <TableCell>
              <DueText due={item.due_at} overdue={item.overdue} />
            </TableCell>
            <TableCell className="whitespace-normal">
              <FlagLabels flags={item.ticket_flags} />
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}
