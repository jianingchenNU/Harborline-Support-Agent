import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse } from "msw";
import { expect, test, vi } from "vitest";

import { TicketFrame } from "@/components/tickets/ticket-frame";

import { detail, lee, message, TICKET } from "./fixtures";
import { refuse, ticketApi } from "./page";

vi.mock("next/navigation", async () => (await import("./route")).navigation());

const { show, state, onPost } = ticketApi();
const page = <TicketFrame>content</TicketFrame>;
const press = async (name: string) => userEvent.click(await screen.findByRole("button", { name }));
const assignee = { user_id: lee.user_id, name: lee.name };

test("closing says what a later mail does and needs a reason", async () => {
  show(detail({ status: "in_progress", assignee }, null), page);
  onPost("close", () => {
    state.ticket = detail({ status: "closed", assignee }, null);
    return HttpResponse.json({ ticket_id: TICKET, status: "closed" });
  });
  await press("Close ticket…");
  expect(screen.getByRole("group")).toHaveTextContent(
    "A later mail of the buyer opens a new ticket, which the agent works on again.",
  );
  await press("Yes, close the ticket");
  expect(screen.getByRole("alert")).toHaveTextContent("Choose a reason.");
  await userEvent.selectOptions(screen.getByLabelText("Reason"), "other");
  await press("Yes, close the ticket");
  expect(screen.getByRole("alert")).toHaveTextContent("Write the reason.");
  expect(state.posts).toEqual([]);
  await userEvent.type(screen.getByLabelText("What is the reason?"), "Solved by phone");
  await press("Yes, close the ticket");
  expect(await screen.findByText("The ticket is closed.")).toBeInTheDocument();
  expect(state.posts).toEqual([
    ["close", `{"reason":"other","text":"Solved by phone","last_message_id":"${message().id}"}`],
  ]);
  expect(screen.queryByRole("button", { name: "Close ticket…" })).not.toBeInTheDocument();
});

const LATER = { timeout: 8_000 }; // the next poll of the page
const mine = (over: Parameters<typeof detail>[0]) =>
  detail({ status: "in_progress", assignee, ...over }, null);
const own = message({ id: "o", direction: "outbound", from_ticket_buyer: null });

test("our own reply going out does not lock the form", async () => {
  show(mine({}), page);
  onPost("close", () => HttpResponse.json({ ticket_id: TICKET, status: "closed" }));
  await press("Close ticket…");
  await userEvent.selectOptions(screen.getByLabelText("Reason"), "answered");
  state.ticket = mine({ status: "awaiting_customer", messages: [message(), own] });
  expect(await screen.findByText("Awaiting customer", {}, LATER)).toBeInTheDocument();
  expect(screen.queryByText("This has changed")).not.toBeInTheDocument();
  await press("Yes, close the ticket");
  expect(await screen.findByText("The ticket is closed.")).toBeInTheDocument();
  expect(state.posts[0]?.[1]).toContain(`"last_message_id":"${message().id}"`);
}, 15_000);

test.each([
  ["The buyer wrote again.", mine({ messages: [message(), message({ id: "n" })] })],
  ["Kim has this ticket now.", mine({ assignee: { user_id: "kim", name: "Kim" } })],
  ["Somebody changed the status to “Escalated”.", mine({ status: "escalated" })],
])(
  "the form is locked and says: %s",
  async (words, changed) => {
    show(mine({}), page);
    await press("Close ticket…");
    state.ticket = changed;
    expect(await screen.findByText(words, {}, LATER)).toBeInTheDocument();
    expect(screen.getByText("This has changed")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Yes, close the ticket" })).toBeDisabled();
    await press("Decide again");
    expect(screen.getByRole("button", { name: "Yes, close the ticket" })).toBeEnabled();
  },
  15_000,
);

test("a reply still on its way is named, and the form can be sent again", async () => {
  show(mine({}), page);
  onPost("close", () => refuse(409, "reply_in_progress"));
  await press("Close ticket…");
  await userEvent.selectOptions(screen.getByLabelText("Reason"), "answered");
  await press("Yes, close the ticket");
  expect(await screen.findByRole("alert")).toHaveTextContent("still on its way");
  expect(screen.queryByText("This has changed")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Yes, close the ticket" })).toBeEnabled();
});
