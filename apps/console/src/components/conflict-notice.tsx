"use client";

import { mayPass } from "@/api/query-client";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import type { DecisionState } from "@/hooks/use-decision";
import { errorText } from "@/lib/error-text";

/** The answer to a decision that did not count or may not have; shows nothing otherwise. */
export function ConflictNotice<Result>({
  decision: { state, decideAgain, reloadAgain },
  onClose,
  change,
}: {
  decision: { state: DecisionState<Result>; decideAgain: () => void; reloadAgain: () => void };
  /** Given when the reload shows that nothing is left to decide: "Close" replaces the choice. */
  onClose?: () => void;
  /** What changed on the page, in words. */
  change?: string | null;
}) {
  if (state.status === "refused") {
    return (
      <Alert variant="destructive">
        <AlertTitle>Not accepted</AlertTitle>
        <AlertDescription>{errorText(state.error)}</AlertDescription>
      </Alert>
    );
  }
  if (state.status !== "stale") return null;
  const unknown = state.error !== null && state.error.status !== 409;
  return (
    <Alert>
      <AlertTitle className="line-clamp-none">
        {unknown ? "It is not known whether your decision counted" : "This has changed"}
      </AlertTitle>
      <AlertDescription>
        {state.error && (!unknown || mayPass(state.error)) && <p>{errorText(state.error)}</p>}
        {!state.error && change && <p>{change}</p>}
        {!unknown && (
          <p>
            {state.error ? "Your decision was not recorded." : "What you entered was not sent."}
          </p>
        )}
        {state.reload === "running" && <p>Loading the current state…</p>}
        {state.reload === "failed" && (
          <>
            <p>The current state could not be loaded.</p>
            <Button variant="outline" size="sm" onClick={reloadAgain}>
              Load again
            </Button>
          </>
        )}
        {state.reload === "finished" && (
          <>
            <p>
              {onClose
                ? "The current state is shown. There is nothing left to decide here."
                : "The current state is shown. Check it, then decide again. Nothing is sent by itself."}
            </p>
            <Button variant="outline" size="sm" onClick={onClose ?? decideAgain}>
              {onClose ? "Close" : "Decide again"}
            </Button>
          </>
        )}
      </AlertDescription>
    </Alert>
  );
}
