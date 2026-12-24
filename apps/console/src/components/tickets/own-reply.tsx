"use client";

import { useState } from "react";

import { api } from "@/api/client";
import { hasRole, useUser } from "@/api/session";
import type { OwnReplyBody, ReleaseResult, ReplyTarget, TicketDetail } from "@/api/types";
import { ConfirmPanel } from "@/components/confirm-panel";
import { ConflictNotice } from "@/components/conflict-notice";
import { ReplyEditor } from "@/components/reply-editor";
import { ErrorState, LoadingState } from "@/components/states";
import { DraftWithAi } from "@/components/tickets/draft-request";
import { Button } from "@/components/ui/button";
import { UntrustedText } from "@/components/untrusted-text";
import { useDecision } from "@/hooks/use-decision";
import { usePolledQuery } from "@/hooks/use-polled-query";
import type { ReplyInput } from "@/lib/reply-text";
import { ticketPath } from "@/lib/ticket-links";

/** Whether this person may answer and close the ticket: the API checks it again. */
export function useOwnsTicket(ticket: TicketDetail): boolean {
  const user = useUser();
  return (
    ticket.assignee?.user_id === user.user_id &&
    ticket.status !== "closed" &&
    (ticket.status !== "escalated" || hasRole(user, ["compliance", "admin"]))
  );
}

/** The person who has taken the ticket writes to the buyer. */
export function OwnReply({ ticket }: { ticket: TicketDetail }) {
  const [open, setOpen] = useState(false);
  const [closed, setClosed] = useState(false); // the focus goes back to the button
  const owns = useOwnsTicket(ticket);
  if (open) {
    return (
      <TargetedForm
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
    <Button autoFocus={closed} onClick={() => setOpen(true)}>
      Write a reply…
    </Button>
  );
}

function TargetedForm({ ticket, onClose }: { ticket: TicketDetail; onClose: () => void }) {
  const { data, error, refetch } = usePolledQuery<ReplyTarget>(
    `${ticketPath(ticket.id)}/reply-target`,
  );
  if (data === undefined) {
    return error ? <ErrorState error={error} onRetry={() => void refetch()} /> : <LoadingState />;
  }
  return <ReplyForm ticket={ticket} target={data} onClose={onClose} />;
}

function ReplyForm({
  ticket,
  target,
  onClose,
}: {
  ticket: TicketDetail;
  target: ReplyTarget;
  onClose: () => void;
}) {
  // One id for one reply: sending it twice, also after a lost answer, is one mail.
  const [replyId] = useState(() => crypto.randomUUID());
  const [reply, setReply] = useState<ReplyInput>({ text: "", confirmed: [] });
  // The draft that was put into the field, until the person empties the field: the reply then says
  // that AI helped.
  const [suggestion, setSuggestion] = useState<string | null>(null);
  function change(input: ReplyInput): void {
    setReply(input);
    if (input.text === "") setSuggestion(null);
  }
  const decision = useDecision({
    version: `${target.message_id ?? ""} ${target.to_addr ?? ""}`,
    send: (input: ReplyInput, version) => {
      const [messageId = ""] = String(version).split(" ");
      return api<ReleaseResult>("POST", `${ticketPath(ticket.id)}/replies`, {
        body: {
          reply_id: replyId,
          message_id: messageId,
          reply_text: input.text,
          confirmed_amounts: input.confirmed,
          ...(suggestion !== null && { suggestion_id: suggestion }),
        } satisfies OwnReplyBody,
      });
    },
    reload: ["/v1/tickets"],
  });
  const { state } = decision;

  if (state.status === "done") {
    return (
      <div role="status" className="grid justify-items-start gap-2 text-sm">
        <p>
          {state.result.send_enqueued
            ? "Your reply is stored. The service sends it, once."
            : "Your reply is stored, but the sending is not queued yet. Close this and use “Release again”."}
        </p>
        <Button variant="outline" size="sm" onClick={onClose}>
          Close
        </Button>
      </div>
    );
  }
  if (target.to_addr === null) {
    return (
      <div className="grid justify-items-start gap-2 text-sm">
        <p>
          No reply can be sent: this ticket has no message from a verified contact of the buyer, so
          there is no registered address to send it to.
        </p>
        <Button variant="outline" size="sm" onClick={onClose}>
          Close
        </Button>
      </div>
    );
  }
  return (
    <ConfirmPanel title="Write a reply">
      <p className="text-sm">
        It answers the newest message of the buyer. The service puts “Harborline Customer Support”
        under it, in the language of the reply. A sent reply cannot be called back.
      </p>
      {suggestion !== null && (
        <p className="text-sm">
          The reply also says that it was written with the help of AI and checked by a person. To
          leave that out, empty the field and write the reply yourself.
        </p>
      )}
      <p>
        The reply goes to: <UntrustedText text={target.to_addr} />
      </p>
      <ConflictNotice decision={decision} />
      <DraftWithAi
        path={`${ticketPath(ticket.id)}/draft-requests`}
        text={reply.text}
        locked={decision.locked}
        onUse={(draft, text) => {
          setReply({ text, confirmed: [] });
          setSuggestion(draft.id);
        }}
      />
      <ReplyEditor
        ticketId={ticket.id}
        target={{}}
        value={reply}
        onChange={change}
        signature={null}
        refused={state.status === "refused" ? state.error : null}
        locked={decision.locked}
      />
      <div className="flex gap-2">
        <Button
          disabled={decision.locked || reply.text.trim() === ""}
          onClick={() => void decision.decide(reply)}
        >
          {state.status === "sending" ? "Sending…" : "Send the reply"}
        </Button>
        <Button variant="outline" disabled={state.status === "sending"} onClick={onClose}>
          Cancel
        </Button>
      </div>
    </ConfirmPanel>
  );
}
