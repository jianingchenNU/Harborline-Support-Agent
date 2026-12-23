import type { EventActor, Finding, TicketDraft } from "@/api/types";
import { StatusLabel } from "@/components/status-label";
import { UntrustedText } from "@/components/untrusted-text";
import { TimeText } from "@/components/values";
import { codeWords, formatAge } from "@/lib/format";

/** One version of a reply. `now`: when the page last read the ticket, for the age. */
export function DraftCard({ draft, now }: { draft: TicketDraft; now: number }) {
  const age = formatAge(draft.created_at, now);
  return (
    <article
      aria-label={`${codeWords(draft.kind)}, version ${draft.version}`}
      className="grid gap-2 rounded-lg border p-4"
    >
      <p className="flex flex-wrap items-center gap-2 text-sm">
        <strong>
          {codeWords(draft.kind)}, version {draft.version}
        </strong>
        <StatusLabel kind="draft" value={draft.status} />
        {draft.delivery && <StatusLabel kind="delivery" value={draft.delivery.status} />}
        {draft.delivery?.sent_at && <TimeText value={draft.delivery.sent_at} />}
      </p>
      <p className="text-sm text-muted-foreground">
        Written by <ActorText actor={draft.author} />, <TimeText value={draft.created_at} />
        {age && ` (${age} ago)`}, language <UntrustedText text={draft.language} />
      </p>
      <p className="font-medium">
        <UntrustedText text={draft.subject} />
      </p>
      <UntrustedText block text={draft.body_text} />
      <Findings findings={draft.findings} />
    </article>
  );
}

export function Findings({ findings }: { findings: readonly Finding[] }) {
  if (findings.length === 0) {
    return <p className="text-sm text-muted-foreground">The checks found nothing.</p>;
  }
  return (
    <div className="text-sm">
      <p className="font-medium">What the checks found</p>
      <ul className="list-disc pl-5">
        {findings.map(({ check, detail, source }, index) => (
          <li key={index}>
            <UntrustedText text={check} />: <UntrustedText text={detail} />
            {source === "guard" && " (found by the model check)"}
          </li>
        ))}
      </ul>
    </div>
  );
}

export function ActorText({ actor }: { actor: EventActor }) {
  if (actor.type === "agent") return "the agent";
  if (actor.type === "system") return "the system";
  return actor.name === null ? "an unknown user" : <UntrustedText text={actor.name} />;
}
