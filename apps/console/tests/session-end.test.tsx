import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { useSyncExternalStore } from "react";
import { afterEach, expect, test, vi } from "vitest";

import { AppShell } from "@/components/app-shell";
import { Providers } from "@/components/providers";
import { SignInForm } from "@/components/sign-in-form";
import { TicketFrame } from "@/components/tickets/ticket-frame";
import { TicketView } from "@/components/tickets/ticket-view";

import { mockApi } from "./server-stub";
import { detail, DRAFT, lee, TICKET } from "./tickets/fixtures";

// A router that really changes the page's address, unlike the ones of the other tests.
const listeners = new Set<() => void>();
const router = {
  replace: vi.fn((page: string) => {
    window.history.replaceState(null, "", page);
    listeners.forEach((listener) => listener());
  }),
};
const pathname = () => window.location.pathname;
const usePathname = () =>
  useSyncExternalStore((listener) => {
    listeners.add(listener);
    return () => listeners.delete(listener);
  }, pathname);
vi.mock("next/navigation", () => ({
  useRouter: () => router,
  usePathname: () => usePathname(),
  useParams: () => ({ ticketId: TICKET }),
}));

const server = mockApi();
const PAGE = `/tickets/${TICKET}?from=queue`;
const COMMENT = "typed before the session ended";

function Console() {
  if (usePathname() === "/sign-in") return <SignInForm />;
  return (
    <AppShell>
      <TicketFrame>
        <TicketView />
      </TicketFrame>
    </AppShell>
  );
}

afterEach(() => window.history.replaceState(null, "", "/"));

test.each(["the decision", "a poll"])(
  "%s meets an ended session: sign in, the same page, nothing typed kept or sent again",
  async (what) => {
    let signedIn = true;
    const posts: string[] = [];
    const ifSignedIn = (body: object) => () =>
      signedIn
        ? HttpResponse.json(body)
        : HttpResponse.json({ error: "unauthenticated" }, { status: 401 });
    server.use(
      http.get("/v1/auth/me", ifSignedIn(lee)),
      http.get(`/v1/tickets/${TICKET}`, ifSignedIn(detail())),
      http.post(`/v1/tickets/${TICKET}/drafts/${DRAFT}/release`, async ({ request }) => {
        posts.push(await request.text());
        return ifSignedIn({})();
      }),
      http.post("/v1/auth/login", () => {
        signedIn = true;
        return HttpResponse.json(lee);
      }),
    );
    window.history.replaceState(null, "", PAGE);
    render(<Console />, { wrapper: Providers });
    await userEvent.click(await screen.findByRole("button", { name: "Release…" }));
    await userEvent.type(screen.getByLabelText(/Comment/), COMMENT);

    signedIn = false;
    if (what === "a poll") {
      await act(async () => {
        window.dispatchEvent(new Event("visibilitychange"));
      });
    } else {
      await userEvent.click(screen.getByRole("button", { name: "Yes, release and send" }));
    }
    const token = await screen.findByLabelText("Personal access token");
    expect(window.location.pathname + window.location.search).toBe("/sign-in");
    const kept = [
      document.body.innerHTML,
      document.cookie,
      JSON.stringify(window.history.state),
      JSON.stringify({ ...window.localStorage, ...window.sessionStorage }),
    ];
    for (const place of kept) expect(place).not.toContain(COMMENT);

    await userEvent.type(token, "hlpat_not-a-real-token{Enter}");
    expect(await screen.findByRole("button", { name: "Release…" })).toBeInTheDocument();
    expect(window.location.pathname + window.location.search).toBe(PAGE);
    expect(document.body.innerHTML).not.toContain(COMMENT);
    expect(posts).toHaveLength(what === "a poll" ? 0 : 1);
  },
);
