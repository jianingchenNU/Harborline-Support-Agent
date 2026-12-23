"use client";

import { type QueryClient, useQuery } from "@tanstack/react-query";

import { api, ApiError, type ApiPath } from "@/api/client";
import { mayPass } from "@/api/query-client";

export const POLL_MS = 5_000;

/**
 * Reads `path` and reads it again every 5 seconds while the tab is visible. A refusal (403, 404)
 * ends the polling. The last good data stays in `data` when a later read fails.
 */
export function usePolledQuery<T>(path: ApiPath) {
  return useQuery<T, ApiError>({
    queryKey: [path],
    queryFn: ({ signal }) => api<T>("GET", path, { signal }),
    refetchInterval: ({ state }) =>
      state.status === "error" && !mayPass(state.error) ? false : POLL_MS,
    refetchIntervalInBackground: false,
  });
}

/** Reads everything under these paths again now; fails if one of the reads fails. */
export function reloadPaths(client: QueryClient, paths: readonly ApiPath[]): Promise<void> {
  return client.invalidateQueries(
    {
      predicate: ({ queryKey: [key] }) =>
        typeof key === "string" && paths.some((path) => isUnder(key, path)),
    },
    { throwOnError: true },
  );
}

function isUnder(key: string, path: string): boolean {
  return key === path || key.startsWith(`${path}/`) || key.startsWith(`${path}?`);
}
