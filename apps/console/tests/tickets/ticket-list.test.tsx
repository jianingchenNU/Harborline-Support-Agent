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
      return HttpResponse.json({ items, next_cursor });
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
    "autonomy_review",
    "Reply held",
    "Suspected payment fraud",
    "brand_new_flag",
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
  expect(row).toHaveTextContent(/reason: human_requested.*also: injection_suspected/);
  expect(row).toHaveTextContent("Suspected injection");
});

test("Mine is the first tab and marks a ticket whose buyer wrote again", async () => {
  show("queue=mine", [
    summary({ new_message: true }),
    summary({ id: "77777777-7777-4777-8777-777777777777", ticket_no: 7 }),
  ]);
  const [, first, second] = await screen.findAllByRole("row");
  expect(first).toHaveTextContent("New message");
  expect(second).not.toHaveTextContent("New message");
  expect(asked).toEqual(["?queue=mine"]);
  const queues = screen.getByRole("navigation", { name: "Queues" });
  expect(within(queues).getAllByRole("link")[0]).toHaveTextContent("Mine");
});

test("the specialist queue lists a ticket whose buyer asked for a human", async () => {
  show("queue=specialist", [
    summary({
      status_reason: "human_requested",
      flags: ["human_requested"],
      has_held_reply: false,
    }),
  ]);
  const row = (await screen.findAllByRole("row"))[1];
  expect(row).toHaveTextContent("human_requested");
  expect(row).toHaveTextContent("Buyer asked for a human");
  expect(asked).toEqual(["?queue=specialist"]);
});

test.each([
  ["", "?queue=review", "Review"],
  ["queue=escalated&flag=overdue_soon", "?queue=escalated&flag=overdue_soon", "Escalated"],
  ["queue=all", "", "All"],
  ["queue=all&cursor=a%2Bb%3D", "?cursor=a%2Bb%3D", "All"],
  ["queue=nonsense&flag=%3Cb%3E", "?queue=review", "Review"],
])("the address %j asks for %j", async (search, expected, name) => {
  show(search, []);
  await screen.findByText("No tickets in this queue");
  expect(asked).toEqual([expected]);
  const queues = screen.getByRole("navigation", { name: "Queues" });
  expect(within(queues).getByRole("link", { current: "page" })).toHaveTextContent(name);
});

test("tabs keep the flag and drop the page; the filter does the reverse", async () => {
  show("queue=review&flag=bec_suspected&cursor=c2", [summary()]);
  expect(await screen.findByRole("link", { name: "Escalated" })).toHaveAttribute(
    "href",
    "/tickets?queue=escalated&flag=bec_suspected",
  );
  await userEvent.selectOptions(screen.getByLabelText("Flag"), "Unverified sender");
  expect(route.push).toHaveBeenCalledWith("/tickets?queue=review&flag=unverified_sender");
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
  expect(screen.queryByText("No tickets in this queue")).not.toBeInTheDocument();
});
