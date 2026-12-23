import type { Citation } from "@/api/types";
import { UntrustedText } from "@/components/untrusted-text";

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
