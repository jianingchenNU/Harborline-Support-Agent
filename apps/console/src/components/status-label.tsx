import { Badge } from "@/components/ui/badge";
import { UntrustedText } from "@/components/untrusted-text";
import { type LabelKind, labelOf, type Tone } from "@/lib/labels";

const LOOK: Record<Tone, { sign: string; className: string }> = {
  neutral: { sign: "○", className: "border-neutral-500 bg-white text-neutral-900" },
  waiting: { sign: "…", className: "border-blue-700 bg-blue-50 text-blue-950" },
  good: { sign: "✓", className: "border-green-700 bg-green-50 text-green-950" },
  warning: { sign: "!", className: "border-amber-700 bg-amber-50 text-amber-950" },
  stop: { sign: "✕", className: "border-red-700 bg-red-50 text-red-950" },
};

/** A status or flag in words, with a sign and a colour: the colour alone never says anything. */
export function StatusLabel({ kind, value }: { kind: LabelKind; value: string }) {
  const { text, tone } = labelOf(kind, value);
  return (
    <Badge variant="outline" className={LOOK[tone].className}>
      <span aria-hidden="true">{LOOK[tone].sign}</span>
      <UntrustedText text={text} />
    </Badge>
  );
}

/** All flags of a ticket; nothing when there are none. */
export function FlagLabels({ flags }: { flags: readonly string[] }) {
  if (flags.length === 0) return null;
  return (
    <ul aria-label="Flags" className="flex flex-wrap gap-1">
      {flags.map((flag) => (
        <li key={flag}>
          <StatusLabel kind="flag" value={flag} />
        </li>
      ))}
    </ul>
  );
}
