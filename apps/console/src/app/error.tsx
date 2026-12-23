"use client";

import { ErrorState } from "@/components/states";

/** A screen that crashed. The error itself is not shown: it could hold text from outside. */
export default function ErrorPage({ reset }: { reset: () => void }) {
  return (
    <main className="mx-auto max-w-xl p-6">
      <ErrorState error={null} title="This page could not be shown" onRetry={reset} />
    </main>
  );
}
