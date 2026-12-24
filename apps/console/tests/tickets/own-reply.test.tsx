import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, test, vi } from "vitest";

import type { ReplyTarget } from "@/api/types";
import { TicketFrame } from "@/components/tickets/ticket-frame";

import { detail, lee, message, sam, TICKET } from "./fixtures";
import { ticketApi } from "./page";

vi.mock("next/navigation", async () => (await import("./route")).navigation());

const { server, show, state, onPost } = ticketApi();
const MESSAGE = message().id;
const page = <TicketFrame>content</TicketFrame>;
const press = async (name: string) => userEvent.click(await screen.findByRole("button", { name }));
const assignee = { user_id: lee.user_id, name: lee.name };
const taken = () => detail({ status: "in_progress", assignee }, null);

function targetIs(target: ReplyTarget) {
  server.use(http.get(`/v1/tickets/${TICKET}/reply-target`, () => HttpResponse.json(target)));
}

test("the owner writes a reply; a double click sends it once", async () => {
  show(taken(), page);
  targetIs({ message_id: MESSAGE, to_addr: "buyer@example.com" });
  onPost("replies", () =>
    HttpResponse.json({ draft_id: MESSAGE, status: "released", send_enqueued: true }),
  );
  await press("Write a reply…");
  expect(await screen.findByText("buyer@example.com")).toBeInTheDocument();
  await userEvent.type(screen.getByLabelText("Text of the reply"), "Please keep the cups.");
  await userEvent.dblClick(screen.getByRole("button", { name: "Send the reply" }));
  expect(await screen.findByText(/^Your reply is stored/)).toBeInTheDocument();
  expect(state.posts).toHaveLength(1);
  expect(JSON.parse(state.posts[0]?.[1] ?? "")).toEqual({
    reply_id: expect.stringMatching(/^[0-9a-f-]{36}$/) as string,
    message_id: MESSAGE,
    reply_text: "Please keep the cups.",
    confirmed_amounts: [],
  });
});

test("without a registered address the page says why nothing can be sent", async () => {
  show(taken(), page);
  targetIs({ message_id: null, to_addr: null });
  await press("Write a reply…");
  expect(await screen.findByText(/there is no registered address/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Send the reply" })).not.toBeInTheDocument();
});

test("nobody but the owner is offered a reply", async () => {
  show(taken(), page, sam);
  expect(await screen.findByRole("button", { name: "Take ticket…" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Write a reply…" })).not.toBeInTheDocument();
});
