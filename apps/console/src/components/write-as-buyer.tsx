"use client";

import Link from "next/link";
import { type FormEvent, useId, useRef, useState } from "react";

import { api } from "@/api/client";
import type { LiveBuyer, LiveBuyerList, LiveMailBody, LiveMailResult } from "@/api/types";
import { ErrorState, LoadingState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { UntrustedText } from "@/components/untrusted-text";
import { usePolledQuery } from "@/hooks/use-polled-query";
import { errorText } from "@/lib/error-text";

const MAX_PHOTO_BYTES = 5 * 1024 * 1024;
const SELECT = "h-9 rounded-md border border-input bg-background px-2";

type State =
  | { status: "idle" | "sending" }
  | { status: "sent"; ticket: LiveMailResult }
  | { status: "failed"; text: string };

/** Live mode only (the API answers 404 otherwise): a mail that is handled like a real one. */
export function WriteAsBuyer() {
  const { data, error, refetch } = usePolledQuery<LiveBuyerList>("/v1/live/buyers");
  if (data === undefined) {
    return error ? <ErrorState error={error} onRetry={() => void refetch()} /> : <LoadingState />;
  }
  return <MailForm buyers={data.items} />;
}

function MailForm({ buyers }: { buyers: LiveBuyer[] }) {
  const id = useId();
  const [buyerId, setBuyerId] = useState(buyers[0]?.buyer_id ?? "");
  const [ticketId, setTicketId] = useState("");
  const [subject, setSubject] = useState("");
  const [text, setText] = useState("");
  const [state, setState] = useState<State>({ status: "idle" });
  const photo = useRef<HTMLInputElement>(null);
  const buyer = buyers.find((b) => b.buyer_id === buyerId);
  const sending = state.status === "sending";

  async function send(event: FormEvent): Promise<void> {
    event.preventDefault();
    if (subject.trim() === "" || text.trim() === "") {
      setState({ status: "failed", text: "Write a subject and a text." });
      return;
    }
    const file = photo.current?.files?.[0];
    if (file && file.size > MAX_PHOTO_BYTES) {
      setState({ status: "failed", text: "The photo is larger than 5 MB." });
      return;
    }
    setState({ status: "sending" });
    try {
      const body: LiveMailBody = {
        buyer_id: buyerId,
        subject,
        text,
        ...(ticketId !== "" && { ticket_id: ticketId }),
        ...(file && { photo: await base64(file) }),
      };
      const ticket = await api<LiveMailResult>("POST", "/v1/live/mails", { body });
      setState({ status: "sent", ticket });
      setTicketId("");
      setSubject("");
      setText("");
      if (photo.current) photo.current.value = "";
    } catch (error) {
      setState({ status: "failed", text: `The mail was not sent. ${errorText(error)}` });
    }
  }

  return (
    <div className="grid gap-8 md:grid-cols-[2fr_1fr]">
      <form className="grid content-start gap-2" onSubmit={(event) => void send(event)}>
        <Label htmlFor={`${id}-buyer`}>Buyer</Label>
        <select
          id={`${id}-buyer`}
          className={SELECT}
          value={buyerId}
          disabled={sending}
          onChange={(event) => {
            setBuyerId(event.target.value);
            setTicketId("");
          }}
        >
          {buyers.map((b) => (
            <option key={b.buyer_id} value={b.buyer_id}>
              {b.name}
            </option>
          ))}
        </select>
        <Label htmlFor={`${id}-ticket`}>Belongs to</Label>
        <select
          id={`${id}-ticket`}
          className={SELECT}
          value={ticketId}
          disabled={sending}
          onChange={(event) => setTicketId(event.target.value)}
        >
          <option value="">A new conversation</option>
          {buyer?.tickets.map((t) => (
            <option key={t.ticket_id} value={t.ticket_id}>
              {`HL-#${t.ticket_no} ${t.subject ?? ""}`}
            </option>
          ))}
        </select>
        <Label htmlFor={`${id}-subject`}>Subject</Label>
        <Input
          id={`${id}-subject`}
          maxLength={200}
          value={subject}
          readOnly={sending}
          onChange={(event) => setSubject(event.target.value)}
        />
        <Label htmlFor={`${id}-text`}>Text</Label>
        <Textarea
          id={`${id}-text`}
          rows={10}
          maxLength={20_000}
          value={text}
          readOnly={sending}
          onChange={(event) => setText(event.target.value)}
        />
        <Label htmlFor={`${id}-photo`}>Photo (optional, JPEG or PNG, up to 5 MB)</Label>
        <Input
          id={`${id}-photo`}
          ref={photo}
          type="file"
          accept="image/jpeg,image/png"
          disabled={sending}
        />
        <Button type="submit" className="justify-self-start" disabled={sending}>
          {sending ? "Sending…" : "Send the mail"}
        </Button>
        <div role="status">
          {state.status === "sent" && (
            <p>
              The mail has arrived.{" "}
              <Link
                href={`/tickets/${encodeURIComponent(state.ticket.ticket_id)}`}
                className="underline underline-offset-4"
              >
                {`Open HL-#${state.ticket.ticket_no}`}
              </Link>
            </p>
          )}
        </div>
        {state.status === "failed" && (
          <p role="alert" className="text-sm text-destructive">
            {state.text}
          </p>
        )}
      </form>
      {buyer && (
        <aside aria-label="About this buyer" className="grid content-start gap-2 text-sm">
          <p>
            The mail comes from {buyer.contact}, <UntrustedText text={buyer.email} />.
          </p>
          <p className="font-medium">Recent orders at the start of the demo</p>
          <ul className="list-disc pl-5">
            {buyer.orders.map(({ po_no, state: words }) => (
              <li key={po_no}>
                {po_no}: {words}
              </li>
            ))}
          </ul>
        </aside>
      )}
    </div>
  );
}

function base64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",", 2)[1] ?? "");
    reader.onerror = () => reject(new Error("the photo cannot be read"));
    reader.readAsDataURL(file);
  });
}
