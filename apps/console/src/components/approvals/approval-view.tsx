"use client";

import Link from "next/link";
import { useParams } from "next/navigation";

import type { ApprovalDetail, TicketDetail, TicketMessage } from "@/api/types";
import { ActionList } from "@/components/approvals/action-list";
import { approvalPath, DecisionPanel } from "@/components/approvals/decision-panel";
import { DraftText, Photos } from "@/components/approvals/evidence";
import { Decisions, Keys } from "@/components/approvals/keys";
import { Citations } from "@/components/citations";
import { DueText } from "@/components/due-text";
import { MessageCard } from "@/components/message-card";
import { Facts, Section } from "@/components/section";
import { ErrorState, LoadingState } from "@/components/states";
import { FlagLabels, StatusLabel } from "@/components/status-label";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { UntrustedText } from "@/components/untrusted-text";
import { TimeText } from "@/components/values";
import { usePolledQuery } from "@/hooks/use-polled-query";
import { codeWords } from "@/lib/format";
import { readUuid, ticketPage, ticketPath } from "@/lib/ticket-links";

/** One approval request with everything a decision needs (FR-HITL-02), and the decision. */
export function ApprovalView() {
  const id = readUuid(useParams<{ approvalId?: string }>().approvalId);
  return id === null ? <NoApproval /> : <Loaded key={id} id={id} />;
}

function NoApproval() {
  return (
    <>
      <h1 className="mb-2 text-2xl font-semibold">This request does not exist</h1>
      <Link href="/approvals" className="underline underline-offset-4">
        To the approvals
      </Link>
    </>
  );
}

function Loaded({ id }: { id: string }) {
  const { data, error, refetch } = usePolledQuery<ApprovalDetail>(approvalPath(id));
  if (error?.status === 404) return <NoApproval />;
  if (data === undefined) {
    return error ? <ErrorState error={error} onRetry={() => void refetch()} /> : <LoadingState />;
  }
  return (
    <div className="grid gap-8">
      {error && (
        <ErrorState
          error={error}
          title="This request may be out of date"
          onRetry={() => void refetch()}
        />
      )}
      <Page approval={data} />
    </div>
  );
}

function Page({ approval }: { approval: ApprovalDetail }) {
  const ticket = usePolledQuery<TicketDetail>(ticketPath(approval.ticket_id));
  const message = ticket.data?.messages.find(({ id }) => id === approval.message_id);
  return (
    <>
      <Head approval={approval} />
      <Section title="Proposed actions">
        <ActionList approval={approval} />
      </Section>
      <Section title="Risk">
        {approval.ticket_flags.length === 0 ? (
          <p className="text-sm">The ticket has no flags.</p>
        ) : (
          <FlagLabels flags={approval.ticket_flags} />
        )}
      </Section>
      <Section title="What the buyer wrote">
        <BuyerMessage message={message} ticket={ticket} />
      </Section>
      <Section title="Evidence">
        <Photos
          ticketId={approval.ticket_id}
          photos={approval.photos}
          unverified={message !== undefined && message.sender_verified !== true}
        />
        {approval.draft_reply && <Citations citations={approval.draft_reply.citations} />}
      </Section>
      <Section title="Draft reply">
        <DraftText draft={approval.draft_reply} />
      </Section>
      <Section title="Decisions so far">
        <Decisions approval={approval} />
      </Section>
      <Section title="Your decision">
        {approval.status === "awaiting_approval" && (
          <p>
            <strong>What an approval does:</strong> <UntrustedText text={approval.effect} />
          </p>
        )}
        <Keys approval={approval} />
        <DecisionPanel approval={approval} ticket={ticket.data} />
      </Section>
    </>
  );
}

function Head({ approval }: { approval: ApprovalDetail }) {
  return (
    <div className="grid gap-3">
      <h1 className="text-2xl font-semibold">Approval for HL-#{approval.ticket_no}</h1>
      {approval.ticket_flags.includes("example") && (
        <Alert>
          <AlertTitle>Example, no agent run</AlertTitle>
          <AlertDescription>
            This request was made for demonstration. Nothing is carried out after a decision.
          </AlertDescription>
        </Alert>
      )}
      <Facts
        items={[
          ["Status", <StatusLabel key="status" kind="approval" value={approval.status} />],
          ["Ended because", approval.closure_reason && codeWords(approval.closure_reason)],
          ["Risk tier", approval.tier],
          ["Revision", approval.revision],
          ["Requested", <TimeText key="requested" value={approval.requested_at} />],
          ["Due", <DueText key="due" due={approval.due_at} overdue={approval.overdue} />],
          ["Decided", approval.decided_at && <TimeText value={approval.decided_at} />],
          [
            "Ticket",
            <Link
              key="ticket"
              href={ticketPage(approval.ticket_id)}
              className="underline underline-offset-4"
            >
              HL-#{approval.ticket_no}
            </Link>,
          ],
        ]}
      />
    </div>
  );
}

function BuyerMessage({
  message,
  ticket: { data, error, refetch },
}: {
  message: TicketMessage | undefined;
  ticket: ReturnType<typeof usePolledQuery<TicketDetail>>;
}) {
  return (
    <>
      {error && (
        <ErrorState
          error={error}
          title={data ? "This message may be out of date" : "The message could not be loaded"}
          onRetry={() => void refetch()}
        />
      )}
      {message && <MessageCard message={message} />}
      {data && !message && <p className="text-sm">The message is not in the ticket.</p>}
      {!data && !error && <LoadingState />}
    </>
  );
}
