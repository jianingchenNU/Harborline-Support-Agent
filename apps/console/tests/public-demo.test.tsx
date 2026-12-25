import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeEach, expect, test, vi } from "vitest";

import type { PublicDemo } from "@/api/types";
import { AppShell } from "@/components/app-shell";
import { Providers } from "@/components/providers";
import { SignIn } from "@/components/sign-in";
import { DraftWithAi } from "@/components/tickets/draft-request";

import { approvalApi, button } from "./approvals/page";
import { request } from "./approvals/fixtures";

const router = { replace: vi.fn() };
vi.mock("next/navigation", async () => ({
  ...(await import("./approvals/route")).navigation(),
  useRouter: () => router,
}));

const { server, show } = approvalApi();
const demo: PublicDemo = {
  on: true,
  people: [
    { person: "sam", name: "Sam", role: "supervisor" },
    { person: "fei", name: "Fei", role: "finance" },
  ],
  next_reset_at: "2026-12-25T11:00:00Z",
};
const demoIs = (state: PublicDemo) =>
  server.use(http.get("/v1/auth/demo", () => HttpResponse.json(state)));

beforeEach(() => {
  router.replace.mockReset();
});

test("a visitor signs in with one click and reads what this is", async () => {
  demoIs(demo);
  const bodies: unknown[] = [];
  server.use(
    http.post("/v1/auth/demo", async ({ request }) => {
      bodies.push(await request.json());
      return HttpResponse.json({ user_id: "u1", name: "Sam", roles: ["supervisor"] });
    }),
  );
  render(<SignIn />, { wrapper: Providers });
  const notice = await screen.findByRole("status", { name: "Public demo" });
  expect(notice).toHaveTextContent("The company is fictional and the answers are recorded.");
  expect(screen.queryByLabelText("Personal access token")).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Continue as Sam (supervisor)" }));
  expect(bodies).toEqual([{ person: "sam" }]);
  expect(router.replace).toHaveBeenCalledOnce();
});

test("a refused click says why and can be repeated", async () => {
  demoIs(demo);
  server.use(
    http.post("/v1/auth/demo", () =>
      HttpResponse.json({ error: "too_many_requests" }, { status: 429 }),
    ),
  );
  render(<SignIn />, { wrapper: Providers });
  const fei = await screen.findByRole("button", { name: "Continue as Fei (finance)" });
  await userEvent.click(fei);
  expect(await screen.findByText(/Too many requests from your address/)).toBeInTheDocument();
  expect(fei).toBeEnabled();
});

test("outside the public demo the sign-in page asks for an access token", async () => {
  render(<SignIn />, { wrapper: Providers });
  expect(await screen.findByLabelText("Personal access token")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Continue as/ })).not.toBeInTheDocument();
});

test("every page of the public demo says what it is", async () => {
  demoIs(demo);
  server.use(
    http.get("/v1/auth/me", () =>
      HttpResponse.json({ user_id: "u1", name: "Sam", roles: ["supervisor"] }),
    ),
    http.get("/v1/live", () =>
      HttpResponse.json({ on: false, spent: null, limit: null, used_up: false, resets_at: null }),
    ),
  );
  render(<AppShell>inner</AppShell>, { wrapper: Providers });
  expect(await screen.findByRole("status", { name: "Public demo" })).toHaveTextContent(
    /fictional.*recorded.*No real mail is sent.*starts again at/,
  );
});

test("what has no recorded answer is switched off, and the page says where it works", async () => {
  demoIs(demo);
  show(request());
  expect(await screen.findByText(/They work in the local demo/)).toHaveTextContent(
    "“Reject”, “Change the amount” and “Draft with AI” have no recorded answer.",
  );
  expect(await button("Reject…")).toBeDisabled();
  expect(await button("Change the amount…")).toBeDisabled();
  expect(await button("Approve…")).toBeEnabled();
});

test("a draft cannot be asked for in the public demo", async () => {
  demoIs(demo);
  render(
    <DraftWithAi path="/v1/tickets/t/draft-requests" text="" locked={false} onUse={vi.fn()} />,
    {
      wrapper: Providers,
    },
  );
  expect(await screen.findByText(/They work in the local demo/)).toBeInTheDocument();
  expect(await button("Draft with AI")).toBeDisabled();
});
