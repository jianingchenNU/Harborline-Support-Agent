"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";

import { ApiError, type ApiPath } from "@/api/client";
import { mayPass } from "@/api/query-client";
import { reloadPaths } from "@/hooks/use-polled-query";

export type DecisionState<Result> =
  | { status: "ready" }
  | { status: "sending" }
  | { status: "done"; result: Result }
  /**
   * Refused and nothing changed (403, 422, or our own reply is still going out): the same form may
   * be corrected and sent again.
   */
  | { status: "refused"; error: ApiError }
  /**
   * What the person looked at is out of date (409, or a newer version arrived: `error` null), or
   * nobody knows whether the request counted (no answer, 5xx). The form is locked.
   */
  | { status: "stale"; error: ApiError | null; reload: "running" | "failed" | "finished" };

/**
 * One human decision about one version of something. The version on screen when the person began
 * is the one that is sent. Nothing is ever sent again by itself: after a conflict the data is
 * read again and the person has to press "Decide again" (`ConflictNotice`) and fill in the form
 * anew. Put `key={formKey}` on the form so that its old input is gone.
 */
export function useDecision<Input, Result>({
  version,
  send,
  reload,
}: {
  /** Revision of the approval or id of the draft, from the data on screen. */
  version: string | number;
  send: (input: Input, version: string | number) => Promise<Result>;
  /** What is read again after every answer. */
  reload: readonly ApiPath[];
}) {
  const client = useQueryClient();
  const [reviewed, setReviewed] = useState(version);
  const [formKey, setFormKey] = useState(0);
  const [stored, setStored] = useState<DecisionState<Result>>({ status: "ready" });
  const sending = useRef(false);

  const replaced =
    version !== reviewed && (stored.status === "ready" || stored.status === "refused");
  const state: DecisionState<Result> = replaced
    ? { status: "stale", error: null, reload: "finished" }
    : stored;

  async function reloadAfter(error: ApiError): Promise<void> {
    setStored({ status: "stale", error, reload: "running" });
    try {
      await reloadPaths(client, reload);
      setStored({ status: "stale", error, reload: "finished" });
    } catch {
      setStored({ status: "stale", error, reload: "failed" });
    }
  }

  async function decide(input: Input): Promise<void> {
    if (sending.current || (state.status !== "ready" && state.status !== "refused")) return;
    sending.current = true;
    setStored({ status: "sending" });
    try {
      const result = await send(input, reviewed);
      setStored({ status: "done", result });
      // The decision counted; a failed read here is shown by the query itself.
      reloadPaths(client, reload).catch(() => undefined);
    } catch (thrown) {
      const error = thrown instanceof ApiError ? thrown : new ApiError(0, "no_answer");
      if (error.code === "reply_in_progress") {
        setStored({ status: "refused", error });
      } else if (error.status === 409 || mayPass(error) || error.code === "unreadable_answer") {
        await reloadAfter(error);
      } else {
        setStored({ status: "refused", error });
      }
    } finally {
      sending.current = false;
    }
  }

  /** Begins again on the version that is on screen now, with an empty form. */
  function decideAgain(): void {
    if (sending.current || (state.status === "stale" && state.reload !== "finished")) return;
    setReviewed(version);
    setFormKey((key) => key + 1);
    setStored({ status: "ready" });
  }

  function reloadAgain(): void {
    if (state.status === "stale" && state.reload === "failed" && state.error) {
      void reloadAfter(state.error);
    }
  }

  return {
    state,
    /** True unless the form may be filled in and sent. */
    locked: state.status !== "ready" && state.status !== "refused",
    formKey,
    decide,
    decideAgain,
    reloadAgain,
  };
}
