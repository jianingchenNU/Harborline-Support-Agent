import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeEach, expect, test, vi } from "vitest";

import type { DraftRequest } from "@/api/types";
import { TicketFrame } from "@/components/tickets/ticket-frame";

import { detail, lee, message, TICKET } from "./fixtures";
import { ticketApi } from "./page";

vi.mock("next/navigation", async () => (await import("./route")).navigation());

const { server, show, state, onPost } = ticketApi();
const MESSAGE = message().id;
const DRAFT_ID = "77777777-7777-4777-8777-777777777777";
const DRAFT_TEXT = "Thank you for your message. We help with Harborline orders.";
const AI_NOTE = /with the help of AI and checked by a person/;
const press = async (name: string) => userEvent.click(await screen.findByRole("button", { name }));
const field = () => screen.getByLabelText<HTMLTextAreaElement>("Text of the reply");

function request(over: Partial<DraftRequest> = {}): DraftRequest {
  return {
    id: DRAFT_ID,
    message_id: MESSAGE,
    status: "ready",
    reason: null,
    language: "en",
    body_text: DRAFT_TEXT,
    findings: [],
    ...over,
  };
}

/** The own-reply form; the draft is queued first and then as given. */
async function openForm(result: DraftRequest) {
  const assignee = { user_id: lee.user_id, name: lee.name };
  show(detail({ status: "in_progress", assignee }, null), <TicketFrame>content</TicketFrame>);
  server.use(
    http.get(`/v1/tickets/${TICKET}/reply-target`, () =>
      HttpResponse.json({ message_id: MESSAGE, to_addr: "buyer@example.com" }),
    ),
    http.get(`/v1/tickets/${TICKET}/draft-requests/${DRAFT_ID}`, () => HttpResponse.json(result)),
  );
  onPost("draft-requests", () =>
    HttpResponse.json(request({ status: "queued", language: null, body_text: null })),
  );
  onPost("replies", () =>
    HttpResponse.json({ draft_id: MESSAGE, status: "released", send_enqueued: true }),
  );
  await press("Write a reply…");
  await screen.findByRole("button", { name: "Draft with AI" });
}

const sentReply = () =>
  JSON.parse(state.posts.find(([path]) => path === "replies")?.[1] ?? "{}") as object;

const SLOW = { timeout: 4_000 };

beforeEach(() => void (state.posts.length = 0));

test("the draft is put into the empty field and the reply says that AI helped", async () => {
  const finding = { check: "unsupported_claim", detail: "No fact for “today”.", source: "guard" };
  await openForm(request({ findings: [finding] as DraftRequest["findings"] }));
  await userEvent.type(screen.getByLabelText(/What should the draft say/), "Be kind.");
  await press("Draft with AI");
  await waitFor(() => expect(field()).toHaveValue(DRAFT_TEXT), SLOW);
  expect(state.posts).toEqual([["draft-requests", JSON.stringify({ instruction: "Be kind." })]]);
  expect(screen.getByText("No fact for “today”.")).toBeInTheDocument();
  expect(screen.getByText(AI_NOTE)).toBeInTheDocument();

  await userEvent.type(field(), " Lee");
  await press("Send the reply");
  await screen.findByText(/^Your reply is stored/);
  expect(sentReply()).toMatchObject({
    reply_text: `${DRAFT_TEXT} Lee`,
    suggestion_id: DRAFT_ID,
  });
});

test("after the field was emptied the reply does not name the AI", async () => {
  await openForm(request());
  await press("Draft with AI");
  await waitFor(() => expect(field()).toHaveValue(DRAFT_TEXT), SLOW);
  await userEvent.clear(field());
  expect(screen.queryByText(AI_NOTE)).not.toBeInTheDocument();
  await userEvent.type(field(), "My own words.");
  await press("Send the reply");
  await screen.findByText(/^Your reply is stored/);
  expect(sentReply()).not.toHaveProperty("suggestion_id");
});

test("a text in the field is replaced only when the person says so", async () => {
  await openForm(request());
  await userEvent.type(field(), "Hello,");
  await press("Draft with AI");
  await screen.findByRole("button", { name: "Keep my text" }, SLOW);
  expect(field()).toHaveValue("Hello,");
  expect(screen.queryByText(AI_NOTE)).not.toBeInTheDocument();
  await press("Replace my text");
  expect(field()).toHaveValue(DRAFT_TEXT);
  expect(screen.getByText(AI_NOTE)).toBeInTheDocument();
});

test.each([
  ["not_recorded", "The demo has no recorded answer for this. Your text was not changed."],
  ["model_unavailable", "There is no draft now. Your text was not changed."],
] as const)("without a draft (%s) the text stays", async (reason, text) => {
  await openForm(request({ status: "failed", reason, language: null, body_text: null }));
  await userEvent.type(field(), "Hello,");
  await press("Draft with AI");
  expect(await screen.findByText(text, undefined, SLOW)).toBeInTheDocument();
  expect(field()).toHaveValue("Hello,");
});
