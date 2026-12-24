"use client";

import { hasRole, useUser } from "@/api/session";
import type { LiveMode } from "@/api/types";
import { usePolledQuery } from "@/hooks/use-polled-query";
import { type Area, AREAS } from "@/lib/navigation";

/** Live mode and its cost today; undefined until the API has answered. */
export function useLiveMode(): LiveMode | undefined {
  return usePolledQuery<LiveMode>("/v1/live").data;
}

/** The areas this person sees now. */
export function useAreas(): Area[] {
  const user = useUser();
  const live = useLiveMode()?.on === true;
  return AREAS.filter((area) => hasRole(user, area.roles) && (live || !area.live));
}
