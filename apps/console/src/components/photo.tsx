"use client";

import { useState } from "react";

import type { PhotoSummary } from "@/api/types";
import { StatusLabel } from "@/components/status-label";
import { UntrustedText } from "@/components/untrusted-text";
import { cn } from "@/lib/cn";
import { photoPath } from "@/lib/ticket-links";

/**
 * A photo from the buyer's mail with the model's description beside it. The API serves it from this
 * origin and takes its type from the content. A click, Enter or Space makes it larger or small
 * again; Escape makes it small.
 */
export function Photo({
  ticketId,
  attachmentId,
  filename,
  summary,
  unverified = false,
}: {
  ticketId: string;
  attachmentId: string;
  filename: string;
  summary: PhotoSummary | null;
  /** The sender of the message is known not to be verified. */
  unverified?: boolean;
}) {
  const [large, setLarge] = useState(false);
  const [failed, setFailed] = useState(false);
  return (
    <figure className={cn("grid gap-3 text-sm", !large && "sm:grid-cols-[14rem_1fr]")}>
      {failed ? (
        <p>This photo cannot be shown.</p>
      ) : (
        <button
          type="button"
          aria-expanded={large}
          aria-label={large ? "Make the photo smaller" : "Show the photo larger"}
          onClick={() => setLarge(!large)}
          onKeyDown={(event) => {
            if (event.key === "Escape") setLarge(false);
          }}
          className={cn(
            "justify-self-start rounded-md border focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
            large ? "cursor-zoom-out" : "cursor-zoom-in",
          )}
        >
          <img
            src={photoPath(ticketId, attachmentId)}
            alt="Photo from the message"
            onError={() => setFailed(true)}
            className={cn("rounded-md object-contain", large ? "max-h-[85vh]" : "max-h-40")}
          />
        </button>
      )}
      <figcaption className="grid content-start gap-1">
        <span className="font-medium">
          <UntrustedText text={filename} />
        </span>
        {unverified && (
          <span>
            <StatusLabel kind="flag" value="unverified_sender" />
          </span>
        )}
        {summary ? (
          <>
            <span className="text-muted-foreground">
              Description made by a model, may be wrong ({summary.category}):
            </span>
            <UntrustedText text={summary.description} />
          </>
        ) : (
          <span>No description: no model has described this photo.</span>
        )}
      </figcaption>
    </figure>
  );
}
