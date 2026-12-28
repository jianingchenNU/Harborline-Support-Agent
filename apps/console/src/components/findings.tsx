import type { Finding } from "@/api/types";
import { UntrustedText } from "@/components/untrusted-text";
import { codeWords } from "@/lib/format";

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
            <UntrustedText text={codeWords(check)} />: <UntrustedText text={detail} />
            {source === "guard" && " (found by the model check)"}
          </li>
        ))}
      </ul>
    </div>
  );
}
