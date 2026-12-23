import { cn } from "@/lib/cn";
import { splitHidden } from "@/lib/untrusted";

const SHOWN = 3;

/**
 * Text from outside: buyer mail, subjects, names, file names, model output. Plain text nodes, no
 * links, no images. Characters that are invisible or turn the reading direction are shown as
 * marks, and right-to-left text cannot reorder anything around it.
 */
export function UntrustedText({
  text,
  block = false,
  className,
}: {
  text: string;
  /** Keeps line breaks, for message bodies. */
  block?: boolean;
  className?: string;
}) {
  const Tag = block ? "div" : "bdi";
  return (
    <Tag dir="auto" className={cn("break-words", block && "whitespace-pre-wrap", className)}>
      {splitHidden(text).map((part, index) =>
        part.kind === "text" ? part.text : <HiddenMark key={index} codes={part.codes} />,
      )}
    </Tag>
  );
}

function HiddenMark({ codes }: { codes: string[] }) {
  const rest = codes.length - SHOWN;
  return (
    <bdi
      dir="ltr"
      title="Characters in this text that cannot be seen or that turn its direction"
      className="mx-0.5 rounded border border-amber-700 bg-amber-100 px-1 font-mono text-xs text-amber-950"
    >
      <span className="sr-only">hidden: </span>
      {codes.slice(0, SHOWN).join(" ")}
      {rest > 0 && ` and ${rest} more`}
    </bdi>
  );
}
