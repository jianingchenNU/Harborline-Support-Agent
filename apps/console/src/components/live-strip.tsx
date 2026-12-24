"use client";

import { MoneyText, TimeText } from "@/components/values";
import { useLiveMode } from "@/hooks/use-areas";

/** On every page while live mode is on: real models answer, and this is what they have cost today. */
export function LiveStrip() {
  const live = useLiveMode();
  if (!live?.on) return null;
  return (
    <div role="status" aria-label="Live mode" className="border-b bg-muted">
      <p className="mx-auto max-w-6xl px-6 py-2 text-sm">
        <strong>Live mode is on.</strong> Real models answer.{" "}
        {live.spent && live.limit ? (
          <>
            Today: <MoneyText value={live.spent} /> of <MoneyText value={live.limit} />.
          </>
        ) : (
          "What it has cost today cannot be read, so no model is called."
        )}
        {live.spent && live.used_up && (
          <>
            {" "}
            <strong>The money for today is used up.</strong> New mails go to a person. The next day
            starts at {live.resets_at && <TimeText value={live.resets_at} />}.
          </>
        )}
      </p>
    </div>
  );
}
