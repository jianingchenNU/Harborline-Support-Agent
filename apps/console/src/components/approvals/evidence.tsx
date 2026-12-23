import type { ApprovalPhoto, Citation, DraftReply } from "@/api/types";
import { StatusLabel } from "@/components/status-label";
import { Findings } from "@/components/tickets/drafts";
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

const SOURCES: Readonly<Record<Citation["kind"], string>> = {
  kb: "Our document",
  tool: "Result of a lookup",
  verdict: "Policy verdict",
  derived: "Balance computed by code",
  not_found: "Reference without a record",
  executed: "Action that was carried out",
};

export function Citations({ citations }: { citations: readonly Citation[] }) {
  if (citations.length === 0) return <p className="text-sm">The draft reply names no source.</p>;
  return (
    <div className="text-sm">
      <ul aria-label="Sources" className="list-disc pl-5">
        {citations.map(({ id, kind, kb }) => (
          <li key={id}>
            {SOURCES[kind]}:{" "}
            {kb ? (
              <>
                <UntrustedText text={[kb.title ?? kb.doc_id, ...(kb.section ?? [])].join(" / ")} />,
                version <UntrustedText text={kb.version} />
                {(kb.title === null || kb.section === null) && " (this passage is not stored now)"}
              </>
            ) : (
              <UntrustedText text={id} />
            )}
          </li>
        ))}
      </ul>
      <p className="text-muted-foreground">
        The model named these sources. Check yourself whether they support the text.
      </p>
    </div>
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
