"use client";

import { MessageCard } from "@/components/message-card";
import { Section } from "@/components/section";
import { EmptyState } from "@/components/states";
import { DraftCard } from "@/components/tickets/drafts";
import { HeldReplySection } from "@/components/tickets/held-reply";
import { SenderCheck } from "@/components/tickets/sender-check";
import { Approvals, CaseFileBlock, ExecutedActions } from "@/components/tickets/ticket-records";
import { useTicket, useTicketId } from "@/components/tickets/use-ticket";

export function TicketView() {
  const id = useTicketId();
  return id === null ? null : <View id={id} />;
}

function View({ id }: { id: string }) {
  // Loading and errors are shown by the frame around this page (TicketFrame).
  const { data: ticket } = useTicket(id);
  if (ticket === undefined) return null;
  const now = Date.parse(ticket.read_at);
  const others = ticket.drafts.filter(({ id }) => id !== ticket.held_reply?.draft_id);
  return (
    <div className="grid gap-8">
      <HeldReplySection ticket={ticket} now={now} />
      <Section title="Messages">
        {ticket.messages.length === 0 && <EmptyState>No messages</EmptyState>}
        {ticket.messages.map((message) => (
          <MessageCard key={message.id} message={message} photosOf={ticket.id}>
            <SenderCheck ticket={ticket} message={message} />
          </MessageCard>
        ))}
      </Section>
      <Section title={ticket.held_reply ? "Other drafts" : "Drafts"}>
        {others.length === 0 && <EmptyState>No drafts</EmptyState>}
        {others.map((draft) => (
          <DraftCard key={draft.id} draft={draft} now={now} />
        ))}
      </Section>
      <Section title="Approvals">
        <Approvals items={ticket.approvals} />
      </Section>
      <Section title="Actions">
        <ExecutedActions items={ticket.executed_actions} />
      </Section>
      <Section title="Case file">
        <CaseFileBlock files={ticket.case_files} />
      </Section>
    </div>
  );
}
