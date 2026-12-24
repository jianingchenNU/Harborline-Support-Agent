import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse } from "msw";
import { expect, test, vi } from "vitest";

import { TicketFrame } from "@/components/tickets/ticket-frame";

import { APPROVAL, approval, detail, lee, sam, TICKET } from "./fixtures";
import { refuse, ticketApi } from "./page";

vi.mock("next/navigation", async () => (await import("./route")).navigation());

const { show, state, onPost } = ticketApi();
const page = <TicketFrame>content</TicketFrame>;
const press = async (name: string) => userEvent.click(await screen.findByRole("button", { name }));

test("taking a ticket names what ends, needs a second step and is sent once", async () => {
  show(detail({ approvals: [approval()] }), page);
  onPost("takeover", () => {
    const assignee = { user_id: lee.user_id, name: lee.name };
    state.ticket = detail({ status: "in_progress", assignee }, null);
    return HttpResponse.json({
      ticket_id: TICKET,
      status: "in_progress",
      assignee_id: lee.user_id,
      open_approvals: [APPROVAL],
      resume_enqueued: true,
    });
  });
  await press("Take ticket…");
  expect(screen.getByRole("group")).toHaveTextContent("1 waiting approval request will end.");
  expect(state.posts).toEqual([]);
  await press("Yes, take the ticket");
  expect(await screen.findByText(/1 waiting approval request ended/)).toBeInTheDocument();
  expect(state.posts).toEqual([["takeover", ""]]);
  await press("Close");
  expect(screen.getByText(/You have taken this ticket.*you answer the buyer/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Take ticket…" })).not.toBeInTheDocument();
});

test("taking a resolved ticket says who gets the buyer's later messages", async () => {
  show(detail({ status: "resolved" }, null), page);
  await press("Take ticket…");
  expect(screen.getByRole("group")).toHaveTextContent(
    /Later messages from this buyer on it come to you instead of the agent/,
  );
});

test("an escalated ticket is for compliance and admin", async () => {
  const ticket = detail({ status: "escalated", escalated_to: "compliance" }, null);
  const { unmount } = show(ticket, page, sam);
  expect(await screen.findByText(/Only compliance or an admin/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Take ticket…" })).not.toBeInTheDocument();
  unmount();
  show(ticket, page, { ...sam, roles: ["compliance"] });
  expect(await screen.findByRole("button", { name: "Take ticket…" })).toBeEnabled();
});

test.each([
  [403, "role_not_permitted", "Your role does not permit this."],
  [403, "origin_not_allowed", "Open the console at its own address"],
  [404, "not_found", "This does not exist."],
  [422, "validation_error", "did not accept the input"],
])("%d %s is explained", async (status, code, text) => {
  show(detail(), page);
  onPost("takeover", () => refuse(status, code));
  await press("Take ticket…");
  await press("Yes, take the ticket");
  expect(await screen.findByRole("alert")).toHaveTextContent(text);
});

test("a closed ticket cannot be taken", async () => {
  show(detail({ status: "closed" }, null), page);
  await screen.findByRole("heading", { name: "Ticket HL-#1042" });
  expect(screen.queryByRole("button", { name: "Take ticket…" })).not.toBeInTheDocument();
});
