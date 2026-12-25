"use client";

import { useEffect, useId, useRef, useState } from "react";

import { api, ApiError, type ApiPath } from "@/api/client";
import { mayPass } from "@/api/query-client";
import type { DraftRequest, DraftRequestBody } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { UntrustedText } from "@/components/untrusted-text";
import { LOCAL_DEMO_ONLY, useSwitchedOff } from "@/hooks/use-public-demo";
import { errorText } from "@/lib/error-text";

export const DRAFT_POLL_MS = 1_500;
const GIVE_UP_MS = 150_000; // the API ends a lost request after 2 minutes

type State =
  | { status: "idle" | "writing" }
  | { status: "offered" | "used"; draft: DraftRequest }
  | { status: "failed"; text: string };

/**
 * Asks for a draft and hands it to the form. It never replaces a text the person has written
 * without asking, and nothing is sent from here.
 */
export function DraftWithAi({
  path,
  text,
  locked,
  onUse,
}: {
  /** `/v1/tickets/<id>/draft-requests` */
  path: ApiPath;
  /** What is in the reply field now. */
  text: string;
  locked: boolean;
  onUse: (draft: DraftRequest, text: string) => void;
}) {
  const id = useId();
  const switchedOff = useSwitchedOff();
  const [instruction, setInstruction] = useState("");
  const [state, setState] = useState<State>({ status: "idle" });
  const now = useRef(text);
  const gone = useRef<AbortController | null>(null);
  useEffect(() => {
    now.current = text;
  }, [text]);
  useEffect(() => () => gone.current?.abort(), []);

  function putIn(draft: DraftRequest): void {
    onUse(draft, draft.body_text ?? "");
    setState({ status: "used", draft });
  }

  async function ask(): Promise<void> {
    const left = new AbortController();
    gone.current = left;
    setState({ status: "writing" });
    try {
      let draft = await api<DraftRequest>("POST", path, {
        body: { instruction } satisfies DraftRequestBody,
      });
      const end = Date.now() + GIVE_UP_MS;
      while (draft.status === "queued" && Date.now() < end) {
        await new Promise((resolve) => setTimeout(resolve, DRAFT_POLL_MS));
        if (left.signal.aborted) return;
        try {
          draft = await api<DraftRequest>("GET", `${path}/${encodeURIComponent(draft.id)}`, {
            signal: left.signal,
          });
        } catch (error) {
          if (!(error instanceof ApiError && mayPass(error))) throw error;
        }
      }
      if (left.signal.aborted) return;
      if (draft.status !== "ready") setState({ status: "failed", text: failedText(draft) });
      else if (now.current.trim() === "") putIn(draft);
      else setState({ status: "offered", draft });
    } catch (error) {
      if (!left.signal.aborted) {
        setState({ status: "failed", text: `There is no draft now. ${errorText(error)}` });
      }
    }
  }

  return (
    <div className="grid w-full justify-items-start gap-2 text-sm">
      <Label htmlFor={id}>What should the draft say? (optional)</Label>
      <Textarea
        id={id}
        rows={2}
        maxLength={500}
        value={instruction}
        readOnly={locked || switchedOff || state.status === "writing"}
        onChange={(event) => setInstruction(event.target.value)}
      />
      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={locked || switchedOff || state.status === "writing"}
        onClick={() => void ask()}
      >
        {state.status === "writing" ? "Writing a draft…" : "Draft with AI"}
      </Button>
      {switchedOff && <p>Drafts on request {LOCAL_DEMO_ONLY}</p>}
      <div role="status" className="grid justify-items-start gap-2">
        {state.status === "failed" && <p>{state.text}</p>}
        {state.status === "offered" && (
          <>
            <p>The draft is ready. Replace the text you have written?</p>
            <UntrustedText
              block
              text={state.draft.body_text ?? ""}
              className="rounded border p-2"
            />
            <div className="flex gap-2">
              <Button type="button" size="sm" disabled={locked} onClick={() => putIn(state.draft)}>
                Replace my text
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => setState({ status: "idle" })}
              >
                Keep my text
              </Button>
            </div>
          </>
        )}
        {state.status === "used" && (
          <p>The draft is in the field. Check and change it before you send it.</p>
        )}
        {(state.status === "offered" || state.status === "used") && (
          <DraftAdvice draft={state.draft} />
        )}
      </div>
    </div>
  );
}

function failedText({ reason }: DraftRequest): string {
  if (reason === "not_recorded") {
    return "The demo has no recorded answer for this. Your text was not changed.";
  }
  if (reason === "budget_exceeded") {
    return "There is no money left for a draft today. Your text was not changed.";
  }
  return "There is no draft now. Your text was not changed.";
}

function DraftAdvice({ draft }: { draft: DraftRequest }) {
  if (draft.findings.length === 0) return <p>The checks of the draft found nothing.</p>;
  return (
    <div>
      <p className="font-medium">What the checks say about the draft</p>
      <ul aria-label="What the checks say about the draft" className="list-disc pl-5">
        {draft.findings.map(({ detail }, index) => (
          <li key={index}>
            <UntrustedText text={detail} />
          </li>
        ))}
      </ul>
    </div>
  );
}
