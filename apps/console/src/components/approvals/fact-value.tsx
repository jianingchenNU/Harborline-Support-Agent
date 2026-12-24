import type { ReactNode } from "react";

import type { Money } from "@/api/types";
import { Facts } from "@/components/section";
import { UntrustedText } from "@/components/untrusted-text";
import { MoneyText } from "@/components/values";
import { codeWords } from "@/lib/format";

/** Every key of a tool call or a verdict; a key this page does not know is shown, not dropped. */
export function FactList({ values }: { values: Readonly<Record<string, unknown>> }) {
  return (
    <Facts
      items={Object.entries(values).map(
        ([name, value]) => [codeWords(name), factText(value)] as const,
      )}
    />
  );
}

function factText(value: unknown): ReactNode {
  if (value === null || value === undefined) return null;
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (isMoney(value)) return <MoneyText value={value} />;
  if (typeof value === "string") return value && <UntrustedText block text={value} />;
  if (Array.isArray(value) && value.length === 0) return "none";
  return <UntrustedText block text={JSON.stringify(value, null, 1)} />;
}

export function isMoney(value: unknown): value is Money {
  if (typeof value !== "object" || value === null) return false;
  const { amount_minor, currency, ...rest } = value as Partial<Money>;
  return (
    typeof amount_minor === "number" &&
    typeof currency === "string" &&
    Object.keys(rest).length === 0
  );
}
