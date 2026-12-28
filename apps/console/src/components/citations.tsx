import type { Citation } from "@/api/types";
import { UntrustedText } from "@/components/untrusted-text";
import { codeWords } from "@/lib/format";

const SOURCES: Readonly<Record<Citation["kind"], string>> = {
  tool: "Result of a lookup",
  kb: "Our document",
  verdict: "Policy verdict",
  derived: "Worked out by code",
  not_found: "Reference without a record",
  executed: "Action that was carried out",
};

/**
 * What follows the kind: "derived:open_balance:INV-1" → "Open balance: INV-1". A reference without
 * a record is what the buyer wrote, unchanged.
 */
function sourceText({ id, kind }: Citation): string {
  const rest = id.slice(id.indexOf(":") + 1);
  if (kind === "not_found") return rest;
  const words = rest.split(":").map((part) => (/^[a-z_]+$/.test(part) ? codeWords(part) : part));
  return words.join(": ");
}

export function Citations({ citations }: { citations: readonly Citation[] }) {
  if (citations.length === 0) return <p className="text-sm">The draft reply names no source.</p>;
  const others = citations.filter(({ kind }) => kind !== "tool");
  const lookups = citations.length - others.length;
  return (
    <div className="text-sm">
      <ul aria-label="Sources" className="list-disc pl-5">
        {lookups > 0 && <li>{lookups === 1 ? SOURCES.tool : `Results of ${lookups} lookups`}</li>}
        {others.map((source) => {
          const { id, kind, kb } = source;
          return (
            <li key={id}>
              {SOURCES[kind]}:{" "}
              {kb ? (
                <>
                  <UntrustedText
                    text={[kb.title ?? kb.doc_id, ...(kb.section ?? [])].join(" / ")}
                  />
                  , version <UntrustedText text={kb.version} />
                  {(kb.title === null || kb.section === null) &&
                    " (this passage is not stored now)"}
                </>
              ) : (
                <UntrustedText text={sourceText(source)} />
              )}
            </li>
          );
        })}
      </ul>
      <p className="text-muted-foreground">
        The model named these sources. Check yourself whether they support the text.
      </p>
    </div>
  );
}
