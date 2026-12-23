"use client";

import { useId, useState } from "react";

import { api } from "@/api/client";
import { hasRole, useUser } from "@/api/session";
import type {
  DiscardResult,
  ReleaseResult,
  ReplyDecisionBody,
  TicketDetail,
  TicketDraft,
} from "@/api/types";
import { ConfirmPanel } from "@/components/confirm-panel";
import { ConflictNotice } from "@/components/conflict-notice";
import { Section } from "@/components/section";
import { DraftCard } from "@/components/tickets/drafts";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { UntrustedText } from "@/components/untrusted-text";
import { TimeText } from "@/components/values";
import { useDecision } from "@/hooks/use-decision";
import { holdReasonText, releaseOffer } from "@/lib/hold-reasons";
import { ticketPath } from "@/lib/ticket-links";

type Action = "release" | "discard";

/** The reply that waits for a person, and the two decisions about it. */
export function HeldReplySection({ ticket, now }: { ticket: TicketDetail; now: number }) {
  const user = useUser();
  const mayDecide = hasRole(user, ["specialist", "supervisor"]);
  // Stays open when the held reply is gone, so that the answer or the conflict can be read.
  const [open, setOpen] = useState<Action | null>(null);
  const [closed, setClosed] = useState<Action | null>(null); // whose button gets the focus back
  const held = ticket.held_reply;
  const draft = ticket.drafts.find(({ id }) => id === held?.draft_id);
  const waiting = unsentRelease(ticket);
  if (held === null && open === null && !(waiting && mayDecide)) return null;

  const offer = held && releaseOffer(held);
  return (
    <Section title="Held reply">
      {held && offer && (
        <>
          <p className="text-sm">
            Held since <TimeText value={held.held_at} />. {holdReasonText(held.reason)}
          </p>
          {offer.kind !== "open" && (
            <p id="release-blocked" className="text-sm">
              <strong>It cannot be released{offer.kind === "blocked" && " now"}.</strong>{" "}
              {offer.why}
            </p>
          )}
          {draft ? (
            <DraftCard draft={draft} now={now} />
          ) : (
            <p className="text-sm">
              The text of this reply is not available, so nobody can decide.
            </p>
          )}
        </>
      )}
      {open !== null && (
        <DecisionForm
          key={open}
          action={open}
          ticket={ticket}
          draft={draft}
          onClose={() => {
            setClosed(open);
            setOpen(null);
          }}
        />
      )}
      {open === null && held && offer && !mayDecide && (
        <p className="text-sm text-muted-foreground">
          A specialist or a supervisor decides about this reply.
        </p>
      )}
      {open === null && held && offer && mayDecide && draft && (
        <div className="flex gap-2">
          {offer.kind !== "never" && (
            <Button
              disabled={offer.kind === "blocked"}
              aria-describedby={offer.kind === "blocked" ? "release-blocked" : undefined}
              autoFocus={closed === "release"}
              onClick={() => setOpen("release")}
            >
              Release…
            </Button>
          )}
          {held.can_discard && (
            <Button
              variant="outline"
              autoFocus={closed === "discard"}
              onClick={() => setOpen("discard")}
            >
              Discard…
            </Button>
          )}
        </div>
      )}
      {open === null && waiting && mayDecide && (
        <ReleaseAgain key={waiting.id} ticket={ticket} draft={waiting} />
      )}
    </Section>
  );
}

/**
 * The newest draft, if it was released and its sending has not started, or started without a result
 * so far. Releasing again repeats the job; for a started one it finds out, and never sends twice.
 */
function unsentRelease({ drafts, flags, held_reply }: TicketDetail): TicketDraft | null {
  const newest = drafts.at(-1);
  if (held_reply !== null || newest?.status !== "released") return null;
  const open =
    newest.delivery === null ||
    (newest.delivery.status === "sending" && !flags.includes("reply_uncertain"));
  return open ? newest : null;
}

function decisionPath(ticket: TicketDetail, draftId: string, action: Action) {
  return `${ticketPath(ticket.id)}/drafts/${encodeURIComponent(draftId)}/${action}` as const;
}

const WORDS = {
  release: {
    title: "Release this reply?",
    effect:
      "The reply is sent to the buyer exactly as shown. Its text cannot be changed, and a sent reply cannot be called back.",
    button: "Yes, release and send",
  },
  discard: {
    title: "Discard this reply?",
    effect: "The reply will never be sent. The ticket stays in human review.",
    button: "Yes, discard",
  },
} as const;

function DecisionForm({
  action,
  ticket,
  draft,
  onClose,
}: {
  action: Action;
  ticket: TicketDetail;
  draft: TicketDraft | undefined;
  onClose: () => void;
}) {
  const commentId = useId();
  const held = ticket.held_reply;
  const decision = useDecision({
    version: reviewedReply(held, action),
    send: (body: ReplyDecisionBody, version) => {
      const [draftId = ""] = String(version).split(" ");
      return api<ReleaseResult | DiscardResult>("POST", decisionPath(ticket, draftId, action), {
        body,
      });
    },
    reload: ["/v1/tickets"],
  });
  const { state } = decision;

  if (state.status === "done") {
    return (
      <div role="status" className="grid justify-items-start gap-2 text-sm">
        <p>{doneText(state.result)}</p>
        <Button variant="outline" size="sm" onClick={onClose}>
          Close
        </Button>
      </div>
    );
  }
  const allowed =
    held !== null &&
    draft !== undefined &&
    (action === "discard" ? held.can_discard : releaseOffer(held).kind === "open");
  return (
    <ConfirmPanel title={WORDS[action].title}>
      <p className="text-sm">{WORDS[action].effect}</p>
      {action === "release" && held?.to_addr && (
        <p>
          The reply goes to: <UntrustedText text={held.to_addr} />
        </p>
      )}
      {action === "release" && draft && <Unanswered ticket={ticket} draft={draft} />}
      <ConflictNotice decision={decision} onClose={allowed ? undefined : onClose} />
      <form
        key={decision.formKey}
        className="grid gap-3"
        onSubmit={(event) => {
          event.preventDefault();
          const comment = new FormData(event.currentTarget).get("comment");
          if (allowed) void decision.decide({ comment: String(comment ?? "") });
        }}
      >
        <Label htmlFor={commentId}>Comment (optional, for the audit trail)</Label>
        <Textarea id={commentId} name="comment" maxLength={1000} readOnly={decision.locked} />
        <div className="flex gap-2">
          <Button
            type="submit"
            variant={action === "discard" ? "destructive" : "default"}
            disabled={decision.locked || !allowed}
          >
            {state.status === "sending" ? "Sending your decision…" : WORDS[action].button}
          </Button>
          <Button
            type="button"
            variant="outline"
            disabled={state.status === "sending"}
            onClick={onClose}
          >
            Cancel
          </Button>
        </div>
      </form>
    </ConfirmPanel>
  );
}

/** The buyer's other messages without a sent reply: this release may end the ticket for them too. */
function Unanswered({ ticket, draft }: { ticket: TicketDetail; draft: TicketDraft }) {
  const answered = new Set(
    ticket.drafts.filter((d) => d.delivery?.status === "sent").map((d) => d.message_id),
  );
  const open = ticket.messages.filter(
    (m) =>
      m.direction === "inbound" &&
      m.from_ticket_buyer &&
      m.id !== draft.message_id &&
      !answered.has(m.id),
  );
  if (open.length === 0) return null;
  return (
    <div className="text-sm">
      <p>
        <strong>No reply was sent to these messages of the buyer.</strong> This release can end the
        ticket. Check that the reply answers them too, or take the ticket instead.
      </p>
      <ul aria-label="Messages without a sent reply" className="list-disc pl-5">
        {open.map((m) => (
          <li key={m.id}>
            <TimeText value={m.received_at} />: <UntrustedText text={m.subject ?? "(no subject)"} />
          </li>
        ))}
      </ul>
    </div>
  );
}

/** What the person decides on: the draft, and for a release also the address it goes to. */
function reviewedReply(held: TicketDetail["held_reply"], action: Action): string {
  if (held === null) return "none";
  return action === "release" ? `${held.draft_id} ${held.to_addr ?? ""}` : held.draft_id;
}

function doneText(result: ReleaseResult | DiscardResult): string {
  if (result.status === "discarded") {
    return "Discarded. This reply will never be sent; the ticket stays in human review.";
  }
  return result.send_enqueued
    ? "Released. The service checks the reply once more and then sends it, once."
    : "Released, but the sending is not queued yet. Close this and use “Release again”.";
}

/** A release that counts while nothing is on its way; repeating it can never send twice. */
function ReleaseAgain({ ticket, draft }: { ticket: TicketDetail; draft: TicketDraft }) {
  const decision = useDecision({
    version: draft.id,
    send: (body: ReplyDecisionBody, draftId) =>
      api<ReleaseResult>("POST", decisionPath(ticket, String(draftId), "release"), { body }),
    reload: ["/v1/tickets"],
  });
  const { state } = decision;
  const queued = state.status === "done" && state.result.send_enqueued;
  const started = draft.delivery !== null;
  return (
    <div className="grid justify-items-start gap-2 text-sm">
      <p role="status">
        {queued
          ? started
            ? "The check is queued."
            : "The sending is queued."
          : started
            ? "Sending has started, but there is no result yet. If that does not change soon, check again. The reply is not sent twice."
            : "This reply is released, but sending has not started. If that does not change soon, release it again. It is still sent only once."}
      </p>
      <ConflictNotice decision={decision} />
      {state.status === "done" && !queued && (
        <Button variant="outline" size="sm" onClick={decision.decideAgain}>
          Not queued. Try once more…
        </Button>
      )}
      {state.status !== "done" && (
        <Button
          variant="outline"
          size="sm"
          disabled={decision.locked}
          onClick={() => void decision.decide({})}
        >
          {started ? "Check again" : "Release again"}
        </Button>
      )}
    </div>
  );
}
