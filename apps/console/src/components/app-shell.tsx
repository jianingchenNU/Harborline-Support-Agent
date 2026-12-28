"use client";

import { useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { type ReactNode, useState } from "react";

import { api, ApiError } from "@/api/client";
import { UserContext, useSession } from "@/api/session";
import type { SignedInUser } from "@/api/types";
import { DemoNotice } from "@/components/demo-notice";
import { LiveStrip } from "@/components/live-strip";
import { ErrorState, LoadingState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { UntrustedText } from "@/components/untrusted-text";
import { useAreas } from "@/hooks/use-areas";
import { cn } from "@/lib/cn";

/** Header, navigation and the signed-in user around every page except sign-in. */
export function AppShell({ children }: { children: ReactNode }) {
  const session = useSession();
  // A 401 is already on its way to the sign-in page (Providers).
  const ended = session.error instanceof ApiError && session.error.status === 401;
  if (ended || session.isPending) return <LoadingState>Checking who is signed in…</LoadingState>;
  if (session.data === undefined) {
    return (
      <main className="mx-auto max-w-xl p-6">
        <ErrorState error={session.error} onRetry={() => void session.refetch()} />
      </main>
    );
  }
  return (
    <UserContext value={session.data}>
      <a
        href="#content"
        className="sr-only focus:not-sr-only focus:absolute focus:bg-background focus:p-2"
      >
        Skip to content
      </a>
      <Header user={session.data} />
      <LiveStrip />
      <DemoNotice />
      <main id="content" className="mx-auto max-w-6xl p-6">
        {children}
      </main>
    </UserContext>
  );
}

function Header({ user }: { user: SignedInUser }) {
  const pathname = usePathname();
  const areas = useAreas();
  return (
    <header className="border-b">
      <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-6 gap-y-2 px-6 py-3">
        <Link href="/" className="font-semibold">
          Harborline Console
        </Link>
        <nav aria-label="Main" className="flex gap-4 text-sm">
          {areas.map(({ href, name }) => {
            const here =
              pathname === href ||
              pathname.startsWith(`${href}/`) ||
              (pathname === "/" && href === "/tickets");
            return (
              <Link
                key={href}
                href={href}
                aria-current={here ? "page" : undefined}
                className={cn(
                  "underline-offset-4 hover:underline",
                  here && "font-semibold underline",
                )}
              >
                {name}
              </Link>
            );
          })}
        </nav>
        <p className="ml-auto text-sm">
          <UntrustedText text={user.name} />{" "}
          <span className="text-muted-foreground">({user.roles.join(", ")})</span>
        </p>
        <SignOut />
      </div>
    </header>
  );
}

function SignOut() {
  const client = useQueryClient();
  const router = useRouter();
  const [state, setState] = useState<"idle" | "sending" | "failed">("idle");

  async function signOut(): Promise<void> {
    setState("sending");
    try {
      await api("POST", "/v1/auth/logout");
    } catch (error) {
      // 401: the session had already ended, and Providers does the rest.
      if (!(error instanceof ApiError && error.status === 401)) setState("failed");
      return;
    }
    client.clear();
    router.replace("/sign-in");
  }

  return (
    <div className="flex items-center gap-2">
      {state === "failed" && (
        <p role="alert" className="text-sm text-destructive">
          Not signed out. Try again.
        </p>
      )}
      <Button
        variant="outline"
        size="sm"
        disabled={state === "sending"}
        onClick={() => void signOut()}
      >
        Sign out
      </Button>
    </div>
  );
}
