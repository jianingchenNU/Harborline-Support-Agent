import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeEach, expect, test, vi } from "vitest";

import type { TicketSummary } from "@/api/types";
import { TicketList } from "@/components/tickets/ticket-list";

import { mockApi } from "../server-stub";
import { lee, summary, TICKET } from "./fixtures";
import { refuse, showAs } from "./page";
import { route } from "./route";

vi.mock("next/navigation", async () => (await import("./route")).navigation());

const server = mockApi();
let asked: string[] = [];

beforeEach(() => {
  asked = [];
  route.push.mockReset();
  route.pathname = "/tickets";
});

function show(search: string, items: TicketSummary[], next_cursor: string | null = null) {
  route.search = search;
  server.use(
    http.get("/v1/tickets", ({ request }) => {
      asked.push(new URL(request.url).search);
      return HttpResponse.json({ items, next_cursor, counts: { to_do: 4, mine: 1 } });
    }),
  );
  return showAs(lee, <TicketList />);
}

test("a row shows what the API sent, and overdue only when the API says so", async () => {
  show("", [
    summary({ flags: ["bec_suspected", "brand_new_flag"], overdue: true, priority: "high" }),
    summary({
      id: "77777777-7777-4777-8777-777777777777",
      ticket_no: 7,
      status: "in_progress",
      status_reason: null,
      assignee: { user_id: "u", name: "Kim" },
      has_held_reply: false,
      sla_due_at: "2001-01-01T00:00:00Z", // long past, but the API does not call it overdue
      priority: null,
      primary_intent: null,
    }),
  ]);
  const [, first, second] = await screen.findAllByRole("row");
  expect(within(first!).getByRole("link", { name: "HL-#1042" })).toHaveAttribute(
    "href",
    `/tickets/${TICKET}`,
  );
  for (const text of [
    "Human review",
    "reason: A person sends the reply",
    "Reply held",
    "Suspected payment fraud",
    "Brand new flag",
    "High",
    "Damage claim",
    "Nobody",
    "08 Dec 2026, 16:00 UTC",
    "Overdue",
  ]) {
    expect(first).toHaveTextContent(text);
  }
  expect(second).toHaveTextContent("Kim");
  expect(second).not.toHaveTextContent(/Overdue|Reply held/);
});

test("a buyer who asks for a human comes first, the older reason stays visible", async () => {
  show("", [
    summary({
      status_reason: "injection_suspected",
      flags: ["injection_suspected", "human_requested"],
    }),
  ]);
  const row = (await screen.findAllByRole("row"))[1];
  expect(row).toHaveTextContent("Buyer asked for a human");
  expect(row).toHaveTextContent("Suspected injection");
  expect(row).not.toHaveTextContent(/reason:|also:/); // the flags say it already
});

test("Mine marks a ticket whose buyer wrote again", async () => {
  show("queue=mine", [
    summary({ new_message: true }),
    summary({ id: "77777777-7777-4777-8777-777777777777", ticket_no: 7 }),
  ]);
  const [, first, second] = await screen.findAllByRole("row");
  expect(first).toHaveTextContent("New message");
  expect(second).not.toHaveTextContent("New message");
  expect(asked).toEqual(["?queue=mine"]);
});

test("three lists; To do comes first and each row says what it waits for", async () => {
  show("", [
    summary({ status: "escalated", waits_for: "compliance" }),
    summary({ id: "7", status: "awaiting_approval", waits_for: "approval" }),
    summary({ id: "8", status: "resolved", waits_for: null }),
  ]);
  const [, first, second, third] = await screen.findAllByRole("row");
  expect(first).toHaveTextContent("Compliance to take it");
  expect(second).toHaveTextContent("An approval");
  expect(third).toHaveTextContent("Nothing");
  const lists = within(screen.getByRole("navigation", { name: "Lists" }));
  expect(lists.getAllByRole("link").map((link) => link.textContent)).toEqual([
    "To do (4)",
    "Mine (1)",
    "All",
  ]);
});

test.each([
  ["", "?queue=to_do", "To do", "Nothing needs a person now. The tickets the agent finished"],
  ["queue=mine&flag=overdue_soon", "?queue=mine&flag=overdue_soon", "Mine", "has this flag"],
  ["queue=all", "", "All", "There are no tickets yet"],
  ["queue=all&cursor=a%2Bb%3D", "?cursor=a%2Bb%3D", "All", "No more tickets"],
  ["queue=nonsense&flag=%3Cb%3E", "?queue=to_do", "To do", "Nothing needs a person now"],
])("the address %j asks for %j", async (search, expected, name, empty) => {
  show(search, []);
  await screen.findByText(new RegExp(empty));
  expect(asked).toEqual([expected]);
  const queues = screen.getByRole("navigation", { name: "Lists" });
  expect(within(queues).getByRole("link", { current: "page" })).toHaveTextContent(name);
});

test("tabs keep the flag and drop the page; the filter does the reverse", async () => {
  show("queue=to_do&flag=bec_suspected&cursor=c2", [summary()]);
  expect(await screen.findByRole("link", { name: /^Mine/ })).toHaveAttribute(
    "href",
    "/tickets?queue=mine&flag=bec_suspected",
  );
  await userEvent.selectOptions(screen.getByLabelText("Flag"), "Unverified sender");
  expect(route.push).toHaveBeenCalledWith("/tickets?queue=to_do&flag=unverified_sender");
});

test("paging: the next page by its cursor, and back to the first", async () => {
  show("queue=all&cursor=c2", [summary()], "c3");
  expect(await screen.findByRole("link", { name: "Next page" })).toHaveAttribute(
    "href",
    "/tickets?queue=all&cursor=c3",
  );
  expect(screen.getByRole("link", { name: "First page" })).toHaveAttribute(
    "href",
    "/tickets?queue=all",
  );
});

test("a refused page shows the error and the way back", async () => {
  route.search = "queue=all&cursor=broken";
  server.use(http.get("/v1/tickets", () => refuse(422, "validation_error")));
  showAs(lee, <TicketList />);
  expect(await screen.findByRole("alert")).toHaveTextContent("did not accept the input");
  expect(screen.getByRole("link", { name: "First page" })).toBeInTheDocument();
  expect(screen.queryByText("There are no tickets yet.")).not.toBeInTheDocument();
});
