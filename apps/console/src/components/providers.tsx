"use client";

import { QueryClientProvider } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { type ReactNode, useEffect, useState } from "react";

import { onUnauthenticated } from "@/api/client";
import { createQueryClient } from "@/api/query-client";
import { rememberPage } from "@/api/session";

export function Providers({ children }: { children: ReactNode }) {
  const [client] = useState(createQueryClient);
  const router = useRouter();

  useEffect(
    () =>
      onUnauthenticated(() => {
        // The session has ended: nothing that was read with it stays in memory.
        client.clear();
        rememberPage();
        router.replace("/sign-in");
      }),
    [client, router],
  );

  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}
