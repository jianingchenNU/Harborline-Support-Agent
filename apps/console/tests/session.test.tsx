import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeEach, expect, test, vi } from "vitest";

import StartPage from "@/app/(console)/page";
import { createQueryClient } from "@/api/query-client";
import type { SignedInUser } from "@/api/types";
import { AppShell } from "@/components/app-shell";
import { Providers } from "@/components/providers";
import { SignInForm } from "@/components/sign-in-form";

import { mockApi } from "./server-stub";

const router = { replace: vi.fn() };
vi.mock("next/navigation", () => ({ useRouter: () => router, usePathname: () => "/tickets/7" }));

const server = mockApi();
const sam: SignedInUser = { user_id: "u1", name: "Sam", roles: ["supervisor"] };
const TOKEN = "hlpat_not-a-real-token";

beforeEach(() => {
  router.replace.mockReset();
});

const field = () => screen.getByLabelText<HTMLInputElement>("Personal access token");

test("the only field is the token, hidden, without autocomplete and without a name", () => {
  render(<SignInForm />, { wrapper: Providers });
  expect(document.querySelectorAll("input")).toHaveLength(1);
  expect(field()).toHaveAttribute("type", "password");
  expect(field()).toHaveAttribute("autocomplete", "off");
  expect(field()).not.toHaveAttribute("name");
});

test("a sign-in sends the token once and keeps it nowhere", async () => {
  const bodies: unknown[] = [];
  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  server.use(
    http.post("/v1/auth/login", async ({ request }) => {
      bodies.push(await request.json());
      await held;
      return HttpResponse.json(sam);
    }),
  );
  const log = vi.spyOn(console, "error");
  const client = createQueryClient();
  client.setQueryData(["/v1/tickets"], "of the user before");
  const { container } = render(
    <QueryClientProvider client={client}>
      <SignInForm />
    </QueryClientProvider>,
  );

  await userEvent.type(field(), `  ${TOKEN} {Enter}`);

  expect(field()).toHaveValue(""); // before the answer
  release();
  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/"));
  expect(bodies).toEqual([{ access_token: TOKEN }]);
  expect(client.getQueryData(["/v1/tickets"])).toBeUndefined();
  expect(client.getQueryData(["/v1/auth/me"])).toEqual(sam);
  const kept = [
    container.innerHTML,
    window.location.href,
    document.cookie,
    JSON.stringify({ ...window.localStorage, ...window.sessionStorage }),
    JSON.stringify(
      client
        .getQueryCache()
        .getAll()
        .map((q) => [q.queryKey, q.state]),
    ),
    JSON.stringify(client.getMutationCache().getAll()),
    JSON.stringify(log.mock.calls),
  ];
  for (const place of kept) expect(place).not.toContain("hlpat_");
  expect(window.localStorage).toHaveLength(0);
  expect(window.sessionStorage).toHaveLength(0);
  log.mockRestore();
});

test.each([
  [401, "unauthenticated", "Sign-in failed. Check your access token."],
  [422, "validation_error", "Sign-in failed. Check your access token."],
  [403, "origin_not_allowed", "Sign-in failed. Check your access token."],
  [503, "unavailable", "The service is not available. Try again later."],
])("a sign-in answered with %d shows one general message", async (status, error, message) => {
  server.use(http.post("/v1/auth/login", () => HttpResponse.json({ error }, { status })));
  render(<SignInForm />, { wrapper: Providers });
  await userEvent.type(field(), `${TOKEN}{Enter}`);
  expect(await screen.findByRole("alert")).toHaveTextContent(message);
  expect(field()).toHaveValue("");
  expect(router.replace).not.toHaveBeenCalled();
});

test("an empty field sends nothing", async () => {
  render(<SignInForm />, { wrapper: Providers });
  await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
  expect(screen.getByRole("alert")).toHaveTextContent("Enter your access token.");
});

test.each([
  ["supervisor", ["Tickets", "Approvals"]],
  ["finance", ["Tickets", "Approvals"]],
  ["compliance", ["Tickets", "Approvals"]],
  ["specialist", ["Tickets"]],
  ["admin", ["Tickets"]],
] as const)("the navigation of the role %s", async (role, names) => {
  server.use(http.get("/v1/auth/me", () => HttpResponse.json({ ...sam, roles: [role] })));
  render(
    <AppShell>
      <StartPage />
    </AppShell>,
    { wrapper: Providers },
  );
  const navigation = await screen.findByRole("navigation", { name: "Main" });
  const links = Array.from(navigation.querySelectorAll("a"));
  expect(links.map((link) => link.textContent)).toEqual(names);
  expect(links[0]).toHaveAttribute("aria-current", "page");
  expect(screen.getByRole("banner")).toHaveTextContent(`Sam (${role})`);
  expect(screen.getByRole("main").querySelectorAll("a")).toHaveLength(names.length);
});

test("without a session nothing is shown and the sign-in page opens", async () => {
  server.use(
    http.get("/v1/auth/me", () => HttpResponse.json({ error: "unauthenticated" }, { status: 401 })),
  );
  render(<AppShell>inner</AppShell>, { wrapper: Providers });
  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/sign-in"));
  expect(screen.queryByText("inner")).not.toBeInTheDocument();
});

test("signing out calls the API, then opens the sign-in page", async () => {
  const signedOut = vi.fn();
  server.use(
    http.get("/v1/auth/me", () => HttpResponse.json(sam)),
    http.post("/v1/auth/logout", () => {
      signedOut();
      return new HttpResponse(null, { status: 204 });
    }),
  );
  render(<AppShell>inner</AppShell>, { wrapper: Providers });
  await userEvent.click(await screen.findByRole("button", { name: "Sign out" }));
  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/sign-in"));
  expect(signedOut).toHaveBeenCalledTimes(1);
});

test("a failed sign-out says so and stays", async () => {
  server.use(
    http.get("/v1/auth/me", () => HttpResponse.json(sam)),
    http.post("/v1/auth/logout", () => HttpResponse.error()),
  );
  render(<AppShell>inner</AppShell>, { wrapper: Providers });
  await userEvent.click(await screen.findByRole("button", { name: "Sign out" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Not signed out");
  expect(router.replace).not.toHaveBeenCalled();
});
