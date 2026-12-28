import type { ReactNode } from "react";

import type { Classification, MessageAttachment, TicketMessage } from "@/api/types";
import { Photo } from "@/components/photo";
import { Facts } from "@/components/section";
import { StatusLabel } from "@/components/status-label";
import { UntrustedText } from "@/components/untrusted-text";
import { MoneyText, TimeText } from "@/components/values";
import { codeWords, formatSize, languageName } from "@/lib/format";
import { reasonText } from "@/lib/reasons";

/** One message of the thread. Everything in it is text from outside. */
export function MessageCard({
  message,
  photosOf,
  children,
}: {
  message: TicketMessage;
  /** The message's ticket, to show its photos; without it only their names are listed. */
  photosOf?: string;
  /** What a person can do about this message. */
  children?: ReactNode;
}) {
  const inbound = message.direction === "inbound";
  return (
    <article
      aria-label={inbound ? "Message received" : "Message sent"}
      className="grid gap-2 rounded-lg border p-4"
    >
      <p className="flex flex-wrap items-center gap-2 text-sm">
        <strong>{inbound ? "Received" : "Sent"}</strong>
        <TimeText value={message.received_at} />
        {inbound && message.sender_verified !== true && (
          <StatusLabel kind="flag" value="unverified_sender" />
        )}
        {inbound && message.from_ticket_buyer !== true && (
          <StatusLabel kind="flag" value="not_ticket_buyer" />
        )}
      </p>
      <Facts
        items={[
          ["From", <UntrustedText key="from" text={message.from_addr} />],
          ["To", <UntrustedText key="to" text={message.to_addrs.join(", ")} />],
          ["Language", message.language && <UntrustedText text={languageName(message.language)} />],
          [
            "Not verified because",
            message.verification_reasons.length > 0 && (
              <UntrustedText text={message.verification_reasons.map(reasonText).join(", ")} />
            ),
          ],
          ["Processing", inbound && message.processed_at === null && "Not finished"],
        ].map(([name, value]) => [name as string, value || null] as const)}
      />
      {message.subject && (
        <p className="font-medium">
          <UntrustedText text={message.subject} />
        </p>
      )}
      {message.body_text ? (
        <UntrustedText block text={message.body_text} />
      ) : (
        <p className="text-sm text-muted-foreground">This message has no text.</p>
      )}
      {message.translated && message.body_en && (
        <details className="text-sm">
          <summary>English working text of the newest part (made by a model)</summary>
          <UntrustedText block text={message.body_en} className="pt-2" />
        </details>
      )}
      {message.attachments.length > 0 && (
        <Attachments
          items={message.attachments}
          photosOf={photosOf}
          unverified={message.sender_verified !== true}
        />
      )}
      {message.classification && <ClassificationText value={message.classification} />}
      {children}
    </article>
  );
}

/** A photo that is not quarantined can be served; the API looks at its content again. */
const isPhoto = ({ mime, quarantined }: MessageAttachment) =>
  !quarantined && mime.trim().toLowerCase().startsWith("image/");

/** Names, descriptions and the photos: the console offers no other file from outside. */
function Attachments({
  items,
  photosOf,
  unverified,
}: {
  items: readonly MessageAttachment[];
  photosOf: string | undefined;
  unverified: boolean;
}) {
  return (
    <div className="text-sm">
      <p className="font-medium">Attachments (no download)</p>
      <ul className="list-disc pl-5">
        {items.map((item) => (
          <li key={item.id}>
            <UntrustedText text={item.filename} /> (<UntrustedText text={item.mime} />,{" "}
            {formatSize(item.size)})
            {item.quarantined && (
              <>
                {" "}
                <StatusLabel kind="flag" value="attachment_quarantined" />{" "}
                <UntrustedText text={reasonText(item.quarantine_reason ?? "")} />
              </>
            )}
            {photosOf !== undefined && isPhoto(item) ? (
              <Photo
                ticketId={photosOf}
                attachmentId={item.id}
                filename={item.filename}
                summary={item.summary}
                unverified={unverified}
              />
            ) : (
              item.summary && (
                <p>
                  Description made by a model, may be wrong ({item.summary.category}):{" "}
                  <UntrustedText text={item.summary.description} />
                </p>
              )
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

function ClassificationText({ value }: { value: Classification }) {
  const { primary, secondary = [], entities } = value;
  const references = [
    entities.so_numbers,
    entities.po_numbers,
    entities.invoice_numbers,
    entities.bl_numbers,
    entities.container_numbers,
    entities.skus,
  ].flatMap((list) => list ?? []);
  const intent = (score: typeof primary) =>
    `${codeWords(score.intent)} (${Math.round(score.confidence * 100)} %)`;
  return (
    <details className="text-sm">
      <summary>Classification: {intent(primary)}</summary>
      <div className="pt-2">
        <Facts
          items={[
            ["Because", primary.evidence && <UntrustedText text={primary.evidence} />],
            ["Also about", secondary.map(intent).join(", ")],
            ["Urgency", codeWords(value.urgency)],
            ["Sentiment", codeWords(value.sentiment)],
            ["References", references.length > 0 && <UntrustedText text={references.join(", ")} />],
            [
              "Amounts",
              entities.amounts &&
                entities.amounts.length > 0 &&
                entities.amounts.map((amount, index) => (
                  <span key={index} className="mr-2">
                    <MoneyText value={amount} />
                  </span>
                )),
            ],
            ["Injection", value.injection_suspected ? "Suspected" : "Not suspected"],
            ["Note", value.notes && <UntrustedText text={value.notes} />],
          ].map(([name, item]) => [name as string, item || null] as const)}
        />
      </div>
    </details>
  );
}
