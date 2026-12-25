"use client";

import { useQuery } from "@tanstack/react-query";

import { api, type ApiError, type ApiPath } from "@/api/client";
import type { PublicDemo } from "@/api/types";

const PATH: ApiPath = "/v1/auth/demo";

/** The public demo: who a visitor can sign in as, and when it starts again. Needs no sign-in. */
export function usePublicDemo() {
  return useQuery<PublicDemo, ApiError>({
    queryKey: [PATH],
    queryFn: ({ signal }) => api<PublicDemo>("GET", PATH, { signal }),
    refetchInterval: ({ state }) => (state.data?.on === false ? false : 30_000),
    refetchIntervalInBackground: false,
  });
}

/** Some actions have no recorded answer: the page switches them off and the API refuses them. */
export function useSwitchedOff(): boolean {
  return usePublicDemo().data?.on === true;
}

export const LOCAL_DEMO_ONLY =
  "have no recorded answer. They work in the local demo (make demo-live).";
