import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, test, vi } from "vitest";

import type { LiveBuyerList, LiveMode } from "@/api/types";
import { AppShell } from "@/components/app-shell";
import { Providers } from "@/components/providers";
import { WriteAsBuyer } from "@/components/write-as-buyer";

import { renderWithClient } from "./helpers";
import { mockApi } from "./server-stub";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: vi.fn() }),
  usePathname: () => "/tickets",
}));

const server = mockApi();
const usd = (amount_minor: number) => ({ amount_minor, currency: "USD" });
const live: LiveMode = {
  on: true,
  spent: usd(12),
  limit: usd(50),
  used_up: false,
  resets_at: "2026-12-25T00:00:00Z",
};
const off: LiveMode = { on: false, spent: null, limit: null, used_up: false, resets_at: null };

function shell(mode: LiveMode) {
  server.use(
    http.get("/v1/auth/me", () =>
      HttpResponse.json({ user_id: "u1", name: "Lee", roles: ["specialist"] }),
    ),
    http.get("/v1/live", () => HttpResponse.json(mode)),
  );
  render(<AppShell>inner</AppShell>, { wrapper: Providers });
}

test("live mode, what it has cost today and the form are shown", async () => {
  shell(live);
  const strip = await screen.findByRole("status", { name: "Live mode" });
  expect(strip).toHaveTextContent(/Live mode is on.*0\.12 of .*0\.50/);
  expect(strip).not.toHaveTextContent("used up");
  expect(screen.getByRole("link", { name: "Write as a buyer" })).toBeInTheDocument();
});

test("when the money for today is used up the page says so", async () => {
  shell({ ...live, spent: usd(49), used_up: true });
  const strip = await screen.findByRole("status", { name: "Live mode" });
  expect(strip).toHaveTextContent("The money for today is used up. New mails go to a person.");
});

test("without live mode there is no strip and no form", async () => {
  shell(off);
  expect(await screen.findByRole("link", { name: "Tickets" })).toBeInTheDocument();
  expect(screen.queryByRole("status", { name: "Live mode" })).not.toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "Write as a buyer" })).not.toBeInTheDocument();
});

test("a mail with a photo goes out as the buyer, on their ticket, and links to it", async () => {
  const buyers: LiveBuyerList = {
    items: [
      {
        buyer_id: "B-1",
        name: "One",
        contact: "Ann",
        email: "a@one.example",
        orders: [],
        tickets: [],
      },
      {
        buyer_id: "B-2",
        name: "Two",
        contact: "Bo",
        email: "b@two.example",
        orders: [{ po_no: "TW-1", state: "shipped" }],
        tickets: [{ ticket_id: "t-7", ticket_no: 7, subject: "Older" }],
      },
    ],
  };
  const bodies: unknown[] = [];
  server.use(
    http.get("/v1/live/buyers", () => HttpResponse.json(buyers)),
    http.post("/v1/live/mails", async ({ request }) => {
      bodies.push(await request.json());
      return HttpResponse.json({ ticket_id: "t-7", ticket_no: 7 });
    }),
  );
  renderWithClient(<WriteAsBuyer />);
  await userEvent.selectOptions(await screen.findByLabelText("Buyer"), "Two");
  expect(within(screen.getByRole("complementary")).getByText("TW-1: shipped")).toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: "Send the mail" }));
  expect(screen.getByRole("alert")).toHaveTextContent("Write a subject and a text.");
  expect(bodies).toEqual([]);

  await userEvent.selectOptions(screen.getByLabelText("Belongs to"), "HL-#7 Older");
  await userEvent.type(screen.getByLabelText("Subject"), "Broken");
  await userEvent.type(screen.getByLabelText("Text"), "Two boxes are broken.");
  await userEvent.upload(
    screen.getByLabelText(/^Photo/),
    new File(["abc"], "p.png", { type: "image/png" }),
  );
  await userEvent.click(screen.getByRole("button", { name: "Send the mail" }));

  expect(await screen.findByRole("link", { name: "Open HL-#7" })).toHaveAttribute(
    "href",
    "/tickets/t-7",
  );
  expect(bodies).toEqual([
    {
      buyer_id: "B-2",
      ticket_id: "t-7",
      subject: "Broken",
      text: "Two boxes are broken.",
      photo: "YWJj",
    },
  ]);
  await waitFor(() => expect(screen.getByLabelText("Text")).toHaveValue(""));
});
