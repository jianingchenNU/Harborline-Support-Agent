"use client";

import { useQuery } from "@tanstack/react-query";
import { createContext, useContext } from "react";

import { api } from "@/api/client";
import type { Role, SignedInUser } from "@/api/types";
import { AREAS } from "@/lib/navigation";

export const SESSION_PATH = "/v1/auth/me";

/** Who is signed in, asked from the API. The browser keeps the answer in memory only. */
export function useSession() {
  return useQuery({
    queryKey: [SESSION_PATH],
    queryFn: ({ signal }) => api<SignedInUser>("GET", SESSION_PATH, { signal }),
  });
}

export const UserContext = createContext<SignedInUser | null>(null);

/** The signed-in user, for components inside the app shell. */
export function useUser(): SignedInUser {
  const user = useContext(UserContext);
  if (user === null) throw new Error("useUser needs the app shell around it");
  return user;
}

/** Decides what is shown, never what is allowed: the API checks the role on every request. */
export function hasRole(user: SignedInUser, roles: readonly Role[]): boolean {
  return user.roles.some((role) => roles.includes(role));
}

// In memory only, and only pages of the console: nothing in an address can lead elsewhere.
let pageOfSession = "/";

/** The session ended on this page. The sign-in page itself is no such page. */
export function rememberPage(): void {
  const { pathname, search } = window.location;
  if (AREAS.some(({ href }) => pathname === href || pathname.startsWith(`${href}/`))) {
    pageOfSession = pathname + search;
  }
}

/** Where a sign-in leads: once to the page the session ended on, else to the start page. */
export function takePage(): string {
  const page = pageOfSession;
  pageOfSession = "/";
  return page;
}
