"use client";

import { TimeText } from "@/components/values";
import { usePublicDemo } from "@/hooks/use-public-demo";

/** What every page of the public demo says. Nothing outside the public demo. */
export function DemoNotice() {
  const demo = usePublicDemo().data;
  if (!demo?.on) return null;
  return (
    <div role="status" aria-label="Public demo" className="border-b bg-muted">
      <p className="mx-auto max-w-6xl px-6 py-2 text-sm">
        <strong>Public demo.</strong> The company is fictional and the answers are recorded. No real
        mail is sent. Other visitors see what you write
        {demo.next_reset_at ? (
          <>
            {" "}
            until everything starts again at <TimeText value={demo.next_reset_at} />.
          </>
        ) : (
          "."
        )}
      </p>
    </div>
  );
}
