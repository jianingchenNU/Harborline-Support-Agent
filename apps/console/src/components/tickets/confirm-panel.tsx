"use client";

import { type ReactNode, useEffect, useRef } from "react";

/** The second step before something that cannot be undone; takes the keyboard focus. */
export function ConfirmPanel({ title, children }: { title: string; children: ReactNode }) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => heading.current?.focus(), []);
  return (
    <div role="group" aria-label={title} className="grid gap-3 rounded-lg border-2 p-4">
      <h3 ref={heading} tabIndex={-1} className="font-semibold outline-none">
        {title}
      </h3>
      {children}
    </div>
  );
}
