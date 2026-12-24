"use client";

import { useId, useState } from "react";

import { api, type ApiError } from "@/api/client";
import type { Money, ReplyCheckBody, ReplyCheckResult, TextFinding } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { UntrustedText } from "@/components/untrusted-text";
import { MoneyText } from "@/components/values";
import type { ReplyInput } from "@/lib/reply-text";
import { ticketPath } from "@/lib/ticket-links";

type Check = "running" | "failed" | ReplyCheckResult;

/**
 * The text of a reply before it is sent, with the checks of it. The check here is for the person;
 * the request that sends the text checks it again, and what that one found (`refused`) shows here
 * too. A change of the text ends what was found and confirmed.
 */
export function ReplyEditor({
  ticketId,
  target,
  value,
  onChange,
  signature,
  refused,
  locked,
}: {
  ticketId: string;
  /** Where the text would go. */
  target: Omit<ReplyCheckBody, "reply_text">;
  value: ReplyInput;
  onChange: (value: ReplyInput) => void;
  /** What the service puts under the text. */
  signature: string | null;
  refused: ApiError | null;
  locked: boolean;
}) {
  const id = useId();
  const [check, setCheck] = useState<{ text: string; answer: Check } | null>(null);
  const [past, setPast] = useState<ApiError | null>(null); // a refusal of an earlier text
  const current = check?.text === value.text ? check.answer : null;
  const refusal = refused !== null && refused !== past ? findingsOf(refused) : null;
  const checked = typeof current === "object" ? current : null;
  const findings = refusal ?? checked?.findings ?? null;

  async function runCheck(): Promise<void> {
    const { text } = value;
    setPast(refused);
    setCheck({ text, answer: "running" });
    let answer: Check;
    try {
      answer = await api<ReplyCheckResult>("POST", `${ticketPath(ticketId)}/reply-check`, {
        body: { ...target, reply_text: text } satisfies ReplyCheckBody,
      });
    } catch {
      answer = "failed";
    }
    // The answer to an earlier text says nothing about a later one.
    setCheck((now) => (now?.text === text ? { text, answer } : now));
  }

  return (
    <div className="grid justify-items-start gap-2">
      <Label htmlFor={id}>Text of the reply</Label>
      <Textarea
        id={id}
        rows={10}
        maxLength={20_000}
        value={value.text}
        readOnly={locked}
        aria-describedby={signature === null ? undefined : `${id}-signature`}
        onChange={(event) => {
          setPast(refused);
          onChange({ text: event.target.value, confirmed: [] });
        }}
      />
      {signature !== null && (
        <div id={`${id}-signature`} className="text-sm text-muted-foreground">
          <p>The service puts this signature under the text:</p>
          <UntrustedText block text={signature} />
        </div>
      )}
      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={locked || current === "running" || value.text.trim() === ""}
        onClick={() => void runCheck()}
      >
        {current === "running" ? "Checking…" : "Check the text"}
      </Button>
      <div role="status" className="grid gap-2 text-sm">
        {current === "failed" && refusal === null && (
          <p>The text could not be checked now. It is checked again when it is sent.</p>
        )}
        {findings && (
          <TextFindings
            findings={findings}
            confirmed={value.confirmed}
            locked={locked}
            onConfirm={(confirmed) => onChange({ ...value, confirmed })}
          />
        )}
        {refusal === null && checked && <ModelCheck result={checked} />}
        <p className="text-muted-foreground">
          Code reads only what is written in digits: amounts with a currency, percentages and dates
          such as 2027-01-15. It does not read numbers in words, amounts without a currency or dates
          with the name of a month. The model check may name them, and it can be wrong.
        </p>
      </div>
    </div>
  );
}

function findingsOf(error: ApiError): TextFinding[] | null {
  const { findings } = error.details;
  return error.code === "reply_text_rejected" && Array.isArray(findings)
    ? (findings as TextFinding[])
    : null;
}

const same = (a: Money, b: Money) => a.amount_minor === b.amount_minor && a.currency === b.currency;

function TextFindings({
  findings,
  confirmed,
  locked,
  onConfirm,
}: {
  findings: readonly TextFinding[];
  confirmed: readonly Money[];
  locked: boolean;
  onConfirm: (confirmed: Money[]) => void;
}) {
  if (findings.length === 0) return <p>The code checks found nothing.</p>;
  const groups = [
    ["Must be changed before it can be sent", findings.filter((f) => f.effect === "block")],
    ["Please check; it can be sent like this", findings.filter((f) => f.effect !== "block")],
  ] as const;
  return groups.map(
    ([title, items]) =>
      items.length > 0 && (
        <div key={title}>
          <p className="font-medium">{title}</p>
          <ul aria-label={title} className="list-disc pl-5">
            {items.map(({ passage, detail, confirmable }, index) => (
              <li key={index}>
                {passage !== null && (
                  <>
                    <strong>
                      <UntrustedText text={passage} />
                    </strong>
                    {": "}
                  </>
                )}
                <UntrustedText text={detail} />
                {confirmable && (
                  <label className="flex items-center gap-2">
                    <input
                      type="checkbox"
                      disabled={locked}
                      checked={confirmed.some((amount) => same(amount, confirmable))}
                      onChange={(event) =>
                        onConfirm([
                          ...confirmed.filter((amount) => !same(amount, confirmable)),
                          ...(event.target.checked ? [confirmable] : []),
                        ])
                      }
                    />
                    <span>
                      I confirm <MoneyText value={confirmable} />. My name and the amount are
                      recorded.
                    </span>
                  </label>
                )}
              </li>
            ))}
          </ul>
        </div>
      ),
  );
}

/** Advice only: the model never refuses a person's text. */
function ModelCheck({ result }: { result: ReplyCheckResult }) {
  if (result.model_check === "not_checked") return <p>Model check: not checked.</p>;
  if (result.model_findings.length === 0) return <p>Model check: found nothing.</p>;
  return (
    <div>
      <p className="font-medium">Advice of the model check</p>
      <ul aria-label="Advice of the model check" className="list-disc pl-5">
        {result.model_findings.map(({ detail }, index) => (
          <li key={index}>
            <UntrustedText text={detail} />
          </li>
        ))}
      </ul>
    </div>
  );
}
