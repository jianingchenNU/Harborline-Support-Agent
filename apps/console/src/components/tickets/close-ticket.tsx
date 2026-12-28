"use client";

import { useId, useState } from "react";

import { api } from "@/api/client";
import type { CloseBody, CloseResult, TicketDetail } from "@/api/types";
import { ConfirmPanel } from "@/components/confirm-panel";
import { ConflictNotice } from "@/components/conflict-notice";
import { useOwnsTicket } from "@/components/tickets/own-reply";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { useDecision } from "@/hooks/use-decision";
import { labelOf } from "@/lib/labels";
import { ticketPath } from "@/lib/ticket-links";

const REASONS: Readonly<Record<CloseBody["reason"], string>> = {
  answered: "The buyer has an answer",
  solved_elsewhere: "Solved in another way",
  duplicate: "Duplicate of another ticket",
  spam: "Spam",
  no_answer_needed: "No answer is needed",
  other: "Another reason",
};

/** The person who has taken the ticket ends it, with a reason. */
export function CloseTicket({ ticket }: { ticket: TicketDetail }) {
  const [open, setOpen] = useState(false);
  const [closed, setClosed] = useState(false); // the focus goes back to the button
  const owns = useOwnsTicket(ticket);
  if (open) {
    return (
      <CloseForm
        ticket={ticket}
        onClose={() => {
          setOpen(false);
          setClosed(true);
        }}
      />
    );
  }
  if (!owns) return null;
  return (
    <Button variant="outline" autoFocus={closed} onClick={() => setOpen(true)}>
      Close ticket…
    </Button>
  );
}

/**
 * What happened since the person opened the form that they must see first; null when nothing did.
 * Our own reply going out is not such a change: it adds a sent message, and the ticket then waits
 * for the customer.
 */
function changeSince(seen: TicketDetail, ticket: TicketDetail): string | null {
  const known = new Set(seen.messages.map(({ id }) => id));
  const added = ticket.messages.filter((m) => m.direction === "inbound" && !known.has(m.id));
  if (added.some((m) => m.from_ticket_buyer)) return "The buyer wrote again.";
  if (added.length > 0) return "A new message arrived on this ticket.";
  if (ticket.assignee?.user_id !== seen.assignee?.user_id) {
    return ticket.assignee === null
      ? "Nobody has this ticket any more."
      : `${ticket.assignee.name ?? "Somebody else"} has this ticket now.`;
  }
  if (ticket.status !== seen.status && ticket.status !== "awaiting_customer") {
    return `Somebody changed the status to “${labelOf("ticket", ticket.status).text}”.`;
  }
  return null;
}

const versionOf = ({ status, assignee, messages }: TicketDetail): string =>
  `${status} ${assignee?.user_id ?? ""} ${messages.length}`;

function CloseForm({ ticket, onClose }: { ticket: TicketDetail; onClose: () => void }) {
  const id = useId();
  const [reason, setReason] = useState<CloseBody["reason"] | "">("");
  const [text, setText] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const [seen, setSeen] = useState(ticket);
  const change = changeSince(seen, ticket);
  const decision = useDecision({
    version: versionOf(change === null ? seen : ticket),
    send: (body: CloseBody) => api<CloseResult>("POST", `${ticketPath(ticket.id)}/close`, { body }),
    reload: ["/v1/tickets"],
  });
  const { state, locked } = decision;

  if (state.status === "done") {
    return (
      <div role="status" className="grid justify-items-start gap-2 text-sm">
        <p>The ticket is closed.</p>
        <Button variant="outline" size="sm" onClick={onClose}>
          Close this message
        </Button>
      </div>
    );
  }

  function confirm(): void {
    if (reason === "") {
      setProblem("Choose a reason.");
    } else if (reason === "other" && text.trim() === "") {
      setProblem("Write the reason.");
    } else {
      setProblem(null);
      const last = seen.messages.findLast(({ direction }) => direction === "inbound");
      void decision.decide({ reason, text: text.trim(), last_message_id: last?.id ?? null });
    }
  }

  return (
    <ConfirmPanel title={`Close ticket HL-#${ticket.ticket_no}?`}>
      <ul className="list-disc pl-5 text-sm">
        <li>No mail is sent to the buyer.</li>
        <li>A closed ticket cannot be opened again.</li>
        <li>A later mail of the buyer opens a new ticket, which the agent works on again.</li>
      </ul>
      <ConflictNotice
        decision={{
          ...decision,
          decideAgain: () => {
            setSeen(ticket);
            decision.decideAgain();
          },
        }}
        change={change}
      />
      <Label htmlFor={`${id}-reason`}>Reason</Label>
      <select
        id={`${id}-reason`}
        value={reason}
        disabled={locked}
        onChange={(event) => setReason(event.target.value as CloseBody["reason"] | "")}
        className="h-9 rounded-md border border-input bg-background px-2"
      >
        <option value="">Choose…</option>
        {Object.entries(REASONS).map(([code, words]) => (
          <option key={code} value={code}>
            {words}
          </option>
        ))}
      </select>
      <Label htmlFor={`${id}-text`}>
        {reason === "other" ? "What is the reason?" : "Note (optional, for the audit trail)"}
      </Label>
      <Textarea
        id={`${id}-text`}
        maxLength={1000}
        value={text}
        readOnly={locked}
        onChange={(event) => setText(event.target.value)}
      />
      {problem && (
        <p role="alert" className="text-sm text-destructive">
          {problem}
        </p>
      )}
      <div className="flex gap-2">
        <Button disabled={locked} onClick={confirm}>
          {state.status === "sending" ? "Closing…" : "Yes, close the ticket"}
        </Button>
        <Button variant="outline" disabled={state.status === "sending"} onClick={onClose}>
          Cancel
        </Button>
      </div>
    </ConfirmPanel>
  );
}
