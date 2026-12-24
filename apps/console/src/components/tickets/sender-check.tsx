"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api } from "@/api/client";
import type { SenderCheckResult, TicketDetail, TicketMessage } from "@/api/types";
import { useOwnsTicket } from "@/components/tickets/own-reply";
import { Button } from "@/components/ui/button";
import { UntrustedText } from "@/components/untrusted-text";
import { reloadPaths } from "@/hooks/use-polled-query";
import { errorText } from "@/lib/error-text";
import { senderReason } from "@/lib/sender-reasons";

/** For a mail of an unverified sender: a new check after the contact was added in the ERP. */
export function SenderCheck({ ticket, message }: { ticket: TicketDetail; message: TicketMessage }) {
  const client = useQueryClient();
  const owns = useOwnsTicket(ticket);
  const [checking, setChecking] = useState(false);
  const [result, setResult] = useState<SenderCheckResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const open =
    message.direction === "inbound" &&
    message.processed_at !== null &&
    message.sender_verified !== true;
  if (!owns || (!open && result === null)) return null;

  async function check(): Promise<void> {
    setChecking(true);
    setError(null);
    try {
      const path = `/v1/tickets/${encodeURIComponent(ticket.id)}/messages/${encodeURIComponent(message.id)}/sender-check`;
      setResult(await api<SenderCheckResult>("POST", path as `/v1/tickets/${string}`));
      reloadPaths(client, ["/v1/tickets"]).catch(() => undefined);
    } catch (thrown) {
      setError(errorText(thrown));
    } finally {
      setChecking(false);
    }
  }

  return (
    <div className="grid justify-items-start gap-2 text-sm">
      {open && (
        <Button variant="outline" size="sm" disabled={checking} onClick={() => void check()}>
          {checking ? "Checking…" : "Check the sender again"}
        </Button>
      )}
      <div role="status">
        {error !== null && <p>{error}</p>}
        {error === null && result !== null && <Outcome result={result} />}
      </div>
    </div>
  );
}

function Outcome({ result }: { result: SenderCheckResult }) {
  if (!result.checked) return <p>The sender was not checked now. Try again in a moment.</p>;
  if (result.reasons.length === 0) {
    return (
      <p>The sender is verified now. You can write a reply; the agent does not start by itself.</p>
    );
  }
  return (
    <>
      <p>The sender is still not verified, so no reply can be sent to them:</p>
      <ul className="list-disc pl-5">
        {result.reasons.map((reason) => (
          <li key={reason}>{senderReason(reason) ?? <UntrustedText text={reason} />}</li>
        ))}
      </ul>
    </>
  );
}
