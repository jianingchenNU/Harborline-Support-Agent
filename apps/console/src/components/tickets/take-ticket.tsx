"use client";

import { useState } from "react";

import { api } from "@/api/client";
import { hasRole, useUser } from "@/api/session";
import type { TakeoverResult, TicketDetail } from "@/api/types";
import { ConfirmPanel } from "@/components/confirm-panel";
import { ConflictNotice } from "@/components/conflict-notice";
import { Button } from "@/components/ui/button";
import { useDecision } from "@/hooks/use-decision";
import { count } from "@/lib/format";
import { ticketPath } from "@/lib/ticket-links";

export function TakeTicket({ ticket }: { ticket: TicketDetail }) {
  const user = useUser();
  const [open, setOpen] = useState(false);
  const [closed, setClosed] = useState(false); // the focus goes back to the button

  function close(): void {
    setOpen(false);
    setClosed(true);
  }

  if (open) return <TakeForm ticket={ticket} onClose={close} />;
  if (ticket.assignee?.user_id === user.user_id) {
    return (
      <p className="text-sm">
        {ticket.status === "closed"
          ? "You had taken this ticket. It is closed."
          : "You have taken this ticket. The agent does nothing on it: you answer the buyer and close the ticket."}
      </p>
    );
  }
  if (ticket.status === "closed") return null;
  if (ticket.status === "escalated" && !hasRole(user, ["compliance", "admin"])) {
    return (
      <p className="text-sm text-muted-foreground">
        Only compliance or an admin can take an escalated ticket.
      </p>
    );
  }
  return (
    <div>
      <Button variant="outline" autoFocus={closed} onClick={() => setOpen(true)}>
        Take ticket…
      </Button>
    </div>
  );
}

function TakeForm({ ticket, onClose }: { ticket: TicketDetail; onClose: () => void }) {
  const decision = useDecision({
    // Another status or owner means that the person decided on something else.
    version: `${ticket.status} ${ticket.assignee?.user_id ?? ""}`,
    send: () => api<TakeoverResult>("POST", `${ticketPath(ticket.id)}/takeover`),
    reload: ["/v1/tickets", "/v1/approvals"],
  });
  const { state } = decision;
  if (state.status === "done") {
    const ended = state.result.open_approvals.length;
    return (
      <div role="status" className="text-sm">
        <p>
          You have taken this ticket.
          {ended > 0 && ` ${count(ended, "waiting approval request")} ended.`}
          {state.result.resume_enqueued === false && " The agent's run is closed a little later."}
        </p>
        <Button variant="outline" size="sm" onClick={onClose}>
          Close
        </Button>
      </div>
    );
  }
  const waiting = ticket.approvals.filter(({ status }) => status === "awaiting_approval").length;
  return (
    <ConfirmPanel title={`Take ticket HL-#${ticket.ticket_no}?`}>
      <ul className="list-disc pl-5 text-sm">
        {ticket.status === "resolved" ? (
          <li>
            This ticket is resolved. Later messages from this buyer on it come to you instead of the
            agent; you find them in the list “Mine”. After 14 days a message opens a new ticket, and
            the agent works on that one.
          </li>
        ) : (
          <li>The agent stops working on this ticket. You answer the buyer yourself.</li>
        )}
        <li>
          You can no longer approve anything on it, and a held reply can no longer be released.
        </li>
        {waiting > 0 && <li>{count(waiting, "waiting approval request")} will end.</li>}
        {ticket.assignee && <li>Somebody else has this ticket now.</li>}
      </ul>
      <ConflictNotice decision={decision} />
      <div className="flex gap-2">
        <Button disabled={decision.locked} onClick={() => void decision.decide(undefined)}>
          {state.status === "sending" ? "Taking…" : "Yes, take the ticket"}
        </Button>
        <Button variant="outline" disabled={state.status === "sending"} onClick={onClose}>
          Cancel
        </Button>
      </div>
    </ConfirmPanel>
  );
}
