import type { EventActor, TicketDraft } from "@/api/types";
import { Citations } from "@/components/citations";
import { Findings } from "@/components/findings";
import { StatusLabel } from "@/components/status-label";
import { UntrustedText } from "@/components/untrusted-text";
import { TimeText } from "@/components/values";
import { codeWords, formatAge, languageName } from "@/lib/format";

/** One version of a reply. `now`: the service's clock when the ticket was read, for the age. */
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
        {age && ` (${age} ago)`}, language <UntrustedText text={languageName(draft.language)} />
      </p>
      <p className="font-medium">
        <UntrustedText text={draft.subject} />
      </p>
      <UntrustedText block text={draft.body_text} />
      <Findings findings={draft.findings} />
      <Citations citations={draft.citations} />
    </article>
  );
}

export function ActorText({ actor }: { actor: EventActor }) {
  if (actor.type === "agent") return "the agent";
  if (actor.type === "system") return "the system";
  return actor.name === null ? "an unknown user" : <UntrustedText text={actor.name} />;
}
