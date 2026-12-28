import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse } from "msw";
import { expect, test, vi } from "vitest";

import { TicketView } from "@/components/tickets/ticket-view";

import { detail, lee, message } from "./fixtures";
import { ticketApi } from "./page";

vi.mock("next/navigation", async () => (await import("./route")).navigation());

const { show, state, onPost } = ticketApi();
const assignee = { user_id: lee.user_id, name: lee.name };
const unknown = message({
  sender_verified: false,
  from_ticket_buyer: false,
  verification_reasons: ["contact_not_found"],
});
const path = `messages/${unknown.id}/sender-check`;
const name = "Check the sender again";
const ticket = (found = unknown, over = {}) =>
  detail({ status: "in_progress", assignee, messages: [found], ...over }, null);

test("a sender who is still unknown: the page says why", async () => {
  show(ticket(), <TicketView />);
  onPost(path, () =>
    HttpResponse.json({ checked: true, can_reply: false, reasons: ["contact_not_found"] }),
  );
  await userEvent.click(await screen.findByRole("button", { name }));
  expect(await screen.findByText("The address is not a contact in the ERP")).toBeInTheDocument();
  expect(screen.getByRole("button", { name })).toBeEnabled();
});

test("a sender who is known now: the page says so and reads the ticket again", async () => {
  show(ticket(), <TicketView />);
  onPost(path, () => {
    state.ticket = ticket(message());
    return HttpResponse.json({ checked: true, can_reply: true, reasons: [] });
  });
  await userEvent.click(await screen.findByRole("button", { name }));
  expect(await screen.findByText(/The sender is verified now\./)).toBeInTheDocument();
  await vi.waitFor(() => expect(screen.queryByRole("button", { name })).not.toBeInTheDocument());
});

test("only the person who has the ticket can ask for it", async () => {
  show(ticket(unknown, { assignee: null }), <TicketView />);
  expect(await screen.findByText("The address is not a contact in the ERP")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
});
