"use client";

import { useInfiniteQuery } from "@tanstack/react-query";

import { api, type ApiError, type ApiPath } from "@/api/client";
import { mayPass } from "@/api/query-client";
import type { TicketEventItem, TicketEventList } from "@/api/types";
import { isMoney } from "@/components/approvals/fact-value";
import { Facts, Section } from "@/components/section";
import { EmptyState, ErrorState, LoadingState } from "@/components/states";
import { ActorText } from "@/components/tickets/drafts";
import { useTicketId } from "@/components/tickets/use-ticket";
import { Button } from "@/components/ui/button";
import { UntrustedText } from "@/components/untrusted-text";
import { TimeText } from "@/components/values";
import { POLL_MS } from "@/hooks/use-polled-query";
import { eventText } from "@/lib/event-texts";
import { formatMoney } from "@/lib/format";
import { ticketPath } from "@/lib/ticket-links";

export function AuditTrail() {
  const id = useTicketId();
  return id === null ? null : <Trail id={id} />;
}

function Trail({ id }: { id: string }) {
  const path: ApiPath = `${ticketPath(id)}/events`;
  const events = useInfiniteQuery({
    queryKey: [path],
    queryFn: ({ pageParam, signal }) =>
      api<TicketEventList>(
        "GET",
        pageParam === null ? path : `${path}?${new URLSearchParams({ cursor: pageParam })}`,
        { signal },
      ),
    initialPageParam: null as string | null,
    getNextPageParam: ({ next_cursor }) => next_cursor,
    refetchInterval: ({ state }) =>
      state.status === "error" && !mayPass(state.error as ApiError) ? false : POLL_MS,
  });
  if (events.data === undefined) {
    return events.error ? (
      <ErrorState error={events.error} onRetry={() => void events.refetch()} />
    ) : (
      <LoadingState />
    );
  }
  const items = inOrder(events.data.pages.flatMap((page) => page.items));
  return (
    <Section title="Audit trail">
      {items.length === 0 && <EmptyState>No events</EmptyState>}
      <ol className="grid gap-3">
        {items.map((event) => (
          <li key={event.id} className="grid gap-2 rounded-lg border p-4">
            <EventText event={event} />
          </li>
        ))}
      </ol>
      {events.error && (
        <ErrorState
          error={events.error}
          title="The trail may be incomplete"
          onRetry={() =>
            void (events.isFetchNextPageError ? events.fetchNextPage() : events.refetch())
          }
        />
      )}
      {events.hasNextPage && (
        <div>
          <Button
            variant="outline"
            disabled={events.isFetchingNextPage}
            onClick={() => void events.fetchNextPage()}
          >
            {events.isFetchingNextPage ? "Loading…" : "Load more"}
          </Button>
        </div>
      )}
    </Section>
  );
}

/** By id: the clock of the demo can stand still, so the times do not give the order. */
function inOrder(items: readonly TicketEventItem[]): TicketEventItem[] {
  return [...new Map(items.map((item) => [item.id, item])).values()].sort((a, b) => a.id - b.id);
}

function EventText({ event }: { event: TicketEventItem }) {
  const text = eventText(event.type);
  return (
    <>
      <p className="flex flex-wrap items-center gap-x-2 text-sm">
        <span className="text-muted-foreground">{event.id}</span>
        {text && <strong>{text}</strong>}
        <code>
          <UntrustedText text={event.type} />
        </code>
        <span>
          by <ActorText actor={event.actor} />
        </span>
        <TimeText value={event.at} />
        {event.trace_url !== null && (
          <a
            href={event.trace_url}
            target="_blank"
            rel="noreferrer"
            className="underline underline-offset-4"
          >
            Open trace
          </a>
        )}
      </p>
      <Facts
        items={[
          ...Object.entries(event.payload).map(
            ([name, value]) =>
              [name, <UntrustedText key={name} block text={payloadText(value)} />] as const,
          ),
          ["Policy version", event.policy_version && <UntrustedText text={event.policy_version} />],
        ]}
      />
    </>
  );
}

function payloadText(value: unknown): string {
  if (Array.isArray(value) && value.length > 0 && value.every(isMoney)) {
    return value.map(formatMoney).join(", ");
  }
  return typeof value === "string" ? value : JSON.stringify(value, null, 2);
}
