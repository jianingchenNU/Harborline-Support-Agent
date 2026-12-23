import type { ApprovalPhoto, DraftReply } from "@/api/types";
import { Findings } from "@/components/findings";
import { StatusLabel } from "@/components/status-label";
import { UntrustedText } from "@/components/untrusted-text";
import { codeWords } from "@/lib/format";

/** File names and what the vision model saw; never the file itself. */
export function Photos({ photos }: { photos: readonly ApprovalPhoto[] }) {
  if (photos.length === 0) return <p className="text-sm">The message has no photos.</p>;
  return (
    <ul aria-label="Photos" className="list-disc pl-5 text-sm">
      {photos.map(({ attachment_id, filename, summary }) => (
        <li key={attachment_id}>
          <UntrustedText text={filename} />:{" "}
          {summary ? (
            <>
              what the model saw ({summary.category}): <UntrustedText text={summary.description} />
            </>
          ) : (
            "no summary, nobody has described this photo"
          )}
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
          language <UntrustedText text={draft.language} />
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
