import type { ApprovalPhoto, DraftReply } from "@/api/types";
import { Findings } from "@/components/findings";
import { Photo } from "@/components/photo";
import { StatusLabel } from "@/components/status-label";
import { UntrustedText } from "@/components/untrusted-text";
import { codeWords, languageName } from "@/lib/format";

/** The buyer's photos of this request, each with the model's description. */
export function Photos({
  ticketId,
  photos,
  unverified,
}: {
  ticketId: string;
  photos: readonly ApprovalPhoto[];
  unverified: boolean;
}) {
  if (photos.length === 0) return <p className="text-sm">The message has no photos.</p>;
  return (
    <ul aria-label="Photos" className="grid gap-4">
      {photos.map(({ attachment_id, filename, summary }) => (
        <li key={attachment_id}>
          <Photo
            ticketId={ticketId}
            attachmentId={attachment_id}
            filename={filename}
            summary={summary}
            unverified={unverified}
          />
        </li>
      ))}
    </ul>
  );
}

export function DraftText({ draft }: { draft: DraftReply | null }) {
  if (draft === null) return <p className="text-sm">There is no draft reply.</p>;
  return (
    <article aria-label="Draft reply" className="grid gap-2 rounded-lg border p-4">
      <p className="flex flex-wrap items-center gap-2 text-sm">
        <strong>
          {codeWords(draft.kind)}, version {draft.version}
        </strong>
        <StatusLabel kind="draft" value={draft.status} />
        <span>
          language <UntrustedText text={languageName(draft.language)} />
        </span>
      </p>
      <p className="font-medium">
        <UntrustedText text={draft.subject} />
      </p>
      <UntrustedText block text={draft.body_text} />
      <Findings findings={draft.findings} />
    </article>
  );
}
