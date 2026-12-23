import { QueryClient } from "@tanstack/react-query";

import { ApiError } from "@/api/client";

export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        // "always": the library must not hold requests back while the browser says it is offline.
        networkMode: "always",
        retry: (failures, error) => failures < 2 && mayPass(error),
      },
      // Nothing that changes data is ever sent a second time by itself.
      mutations: { networkMode: "always", retry: false },
    },
  });
}

/** No answer or a server error may pass; a refusal (4xx) stays a refusal. */
export function mayPass(error: unknown): boolean {
  return error instanceof ApiError && (error.status === 0 || error.status >= 500);
}
