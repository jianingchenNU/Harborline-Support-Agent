import { Fragment, type ReactNode } from "react";

import type { Money } from "@/api/types";
import { Facts } from "@/components/section";
import { UntrustedText } from "@/components/untrusted-text";
import { MoneyText } from "@/components/values";
import { codeWords, plainWords } from "@/lib/format";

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
  if (typeof value === "string") return value && <UntrustedText block text={plainWords(value)} />;
  if (Array.isArray(value)) {
    if (value.length === 0) return "none";
    return (
      <ul>
        {value.map((item, index) => (
          <li key={index}>
            <InlineValue value={item} />
          </li>
        ))}
      </ul>
    );
  }
  return <InlineValue value={value} />;
}

const FIELD_NAMES: Readonly<Record<string, string>> = {
  sku: "Article",
  qty: "Quantity",
  qty_affected: "Quantity",
  new_qty: "New quantity",
};

/** A value inside a row: "Article 85152, Quantity 144". What is nested deeper is in brackets. */
function InlineValue({ value }: { value: unknown }): ReactNode {
  if (value === null || value === undefined || value === "") return "none";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (isMoney(value)) return <MoneyText value={value} />;
  if (typeof value !== "object") return <UntrustedText text={plainWords(String(value))} />;
  const parts: (readonly [string | null, unknown])[] = Array.isArray(value)
    ? value.map((item) => [null, item] as const)
    : Object.entries(value).map(([name, item]) => [FIELD_NAMES[name] ?? codeWords(name), item]);
  if (parts.length === 0) return "none";
  return parts.map(([name, item], index) => {
    const nested = typeof item === "object" && item !== null && !isMoney(item);
    return (
      <Fragment key={index}>
        {index > 0 && ", "}
        {name !== null && `${name} `}
        {nested && "("}
        <InlineValue value={item} />
        {nested && ")"}
      </Fragment>
    );
  });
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
