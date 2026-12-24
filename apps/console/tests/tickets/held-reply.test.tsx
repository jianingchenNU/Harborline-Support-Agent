import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse } from "msw";
import { expect, test, vi } from "vitest";

import type { SignedInUser, TicketDetail } from "@/api/types";
import { TicketFrame } from "@/components/tickets/ticket-frame";
import { TicketView } from "@/components/tickets/ticket-view";
import { releaseOffer } from "@/lib/hold-reasons";

import { detail, DRAFT, draft, lee, message, NEXT_DRAFT, sam } from "./fixtures";
import { refuse, ticketApi } from "./page";

vi.mock("next/navigation", async () => (await import("./route")).navigation());

const { show, state, onPost } = ticketApi();
const page = (
  <TicketFrame>
    <TicketView />
  </TicketFrame>
);
const RELEASE = `drafts/${DRAFT}/release`;
const DISCARD = `drafts/${DRAFT}/discard`;

async function open(ticket: TicketDetail, user?: SignedInUser) {
  show(ticket, page, user);
  return screen.findByRole("region", { name: "Held reply" });
}
const press = (name: string) => userEvent.click(screen.getByRole("button", { name }));
const button = (name: string) => screen.queryByRole("button", { name });

const released = (send_enqueued = true) => {
  state.ticket = detail({ drafts: [draft({ status: "released" })] }, null);
  return HttpResponse.json({ draft_id: DRAFT, status: "released", send_enqueued });
};

test("a release needs a second step and is sent once, with the comment", async () => {
  await open(detail());
  onPost(RELEASE, released);
  await press("Release…");
  expect(state.posts).toEqual([]);
  expect(screen.getByRole("heading", { name: "Release this reply?" })).toHaveFocus();
  await userEvent.type(screen.getByLabelText(/Comment/), "looks right");
  await userEvent.dblClick(screen.getByRole("button", { name: "Yes, release and send" }));
  expect(await screen.findByText(/^Released\. The service checks/)).toBeInTheDocument();
  expect(state.posts).toEqual([[RELEASE, '{"comment":"looks right"}']]);
  expect(button("Release…")).not.toBeInTheDocument();
});

test("cancel sends nothing and gives the focus back", async () => {
  await open(detail());
  await press("Release…");
  await press("Cancel");
  expect(button("Release…")).toHaveFocus();
  expect(state.posts).toEqual([]);
});

test("a discard says that the ticket stays in human review", async () => {
  await open(detail());
  onPost(DISCARD, () => {
    state.ticket = detail({ drafts: [draft({ status: "discarded" })] }, null);
    return HttpResponse.json({ draft_id: DRAFT, status: "discarded" });
  });
  await press("Discard…");
  await press("Yes, discard");
  expect(await screen.findByText(/never be sent; the ticket stays/)).toBeInTheDocument();
  expect(state.posts).toEqual([[DISCARD, '{"comment":""}']]);
  await press("Close");
  expect(screen.queryByRole("region", { name: "Held reply" })).not.toBeInTheDocument();
});

test.each([
  "injection_suspected",
  "unverified_sender",
  "unverified_recipient",
  "guard_failed",
  "guard_unavailable",
  "escalated",
  "human_requested",
  "taken_over",
  "conflicting_records",
  "missing_data",
  "needs_specialist",
  "send_failed",
  "reply_uncertain",
  "newer_message",
  "ticket_changed",
  "a_reason_of_tomorrow",
])("no release is offered for %s", async (reason) => {
  // Even if the API named no block, and also when only the block names the reason.
  await open(detail({}, { reason }));
  expect(button("Release…")).not.toBeInTheDocument();
  expect(button("Discard…")).toBeEnabled();
  expect(screen.getByText(/It cannot be released/)).toBeInTheDocument();
  const { held_reply } = detail({}, { release_blocked_by: { code: "not_releasable", reason } });
  expect(releaseOffer(held_reply!).kind).toBe("never");
});

test.each([
  ["newer_message", null, "The buyer has written again"],
  ["not_held", null, "has an owner"],
  ["not_releasable", "reply_rate_limited", "three automatic replies in 24 hours"],
] as const)("blocked by %s: disabled, with the reason", async (code, reason, text) => {
  await open(detail({}, { release_blocked_by: { code, reason } }));
  expect(button("Release…")).toBeDisabled();
  expect(button("Release…")).toHaveAccessibleDescription(expect.stringContaining(text));
});

test("a mail that may have gone out offers no discard", async () => {
  await open(detail({}, { reason: "reply_uncertain", can_discard: false }));
  expect(button("Discard…")).not.toBeInTheDocument();
});

test("only a specialist or a supervisor gets the buttons", async () => {
  await open(detail(), { ...sam, roles: ["finance", "compliance", "admin"] });
  expect(screen.getByText(/A specialist or a supervisor decides/)).toBeInTheDocument();
  expect(button("Release…")).not.toBeInTheDocument();
  expect(button("Discard…")).not.toBeInTheDocument();
});

test("without the text of the reply nobody can decide", async () => {
  await open(detail({ drafts: [] }), sam);
  expect(button("Release…")).not.toBeInTheDocument();
  expect(button("Discard…")).not.toBeInTheDocument();
});

test.each([
  ["release", "already_decided", { status: "discarded" }, "has already been discarded"],
  ["release", "stale_draft", {}, "There is a newer draft"],
  ["release", "not_held", {}, "no longer waiting for a person"],
  [
    "release",
    "not_releasable",
    { reason: "injection_suspected" },
    "may try to give the agent instructions",
  ],
  ["release", "newer_message", {}, "The buyer has written again"],
  ["discard", "already_decided", { status: "released" }, "has already been released"],
  ["discard", "stale_draft", {}, "There is a newer draft"],
  ["discard", "not_held", {}, "no longer waiting for a person"],
  ["discard", "not_discardable", { reason: "send_failed" }, "the reply may have gone out"],
] as const)(
  "%s refused with 409 %s: explained, nothing repeated",
  async (action, code, details, text) => {
    await open(detail());
    onPost(`drafts/${DRAFT}/${action}`, () => {
      state.ticket = detail({}, null);
      return refuse(409, code, details);
    });
    await press(action === "release" ? "Release…" : "Discard…");
    await press(action === "release" ? "Yes, release and send" : "Yes, discard");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(text);
    expect(alert).toHaveTextContent("Your decision was not recorded.");
    await userEvent.click(await within(alert).findByRole("button", { name: "Close" }));
    expect(state.posts).toHaveLength(1);
  },
);

test("a newer draft locks the open form; the next decision is about the new one", async () => {
  await open(detail());
  onPost(RELEASE, () => {
    state.ticket = detail(
      {
        drafts: [
          draft({ status: "superseded" }),
          draft({ id: NEXT_DRAFT, version: 2, body_text: "A second text." }),
        ],
      },
      { draft_id: NEXT_DRAFT },
    );
    return refuse(409, "stale_draft");
  });
  await press("Release…");
  await userEvent.type(screen.getByLabelText(/Comment/), "about the first");
  await press("Yes, release and send");
  await userEvent.click(await screen.findByRole("button", { name: "Decide again" }));
  expect(screen.getByRole("region", { name: "Held reply" })).toHaveTextContent("A second text.");
  expect(screen.getByLabelText(/Comment/)).toHaveValue("");
  expect(state.posts).toHaveLength(1);
  onPost(`drafts/${NEXT_DRAFT}/release`, () =>
    HttpResponse.json({ draft_id: NEXT_DRAFT, status: "released", send_enqueued: true }),
  );
  await press("Yes, release and send");
  await screen.findByText(/^Released\./);
  expect(state.posts.map(([path]) => path)).toEqual([RELEASE, `drafts/${NEXT_DRAFT}/release`]);
});

test.each([
  [403, "role_not_permitted", "Your role does not permit this."],
  [403, "origin_not_allowed", "Open the console at its own address"],
  [404, "not_found", "This does not exist."],
  [422, "validation_error", "did not accept the input"],
])("%d %s is explained in the open form", async (status, code, text) => {
  await open(detail());
  onPost(RELEASE, () => refuse(status, code));
  await press("Release…");
  await press("Yes, release and send");
  expect(await screen.findByRole("alert")).toHaveTextContent(text);
  expect(state.posts).toHaveLength(1);
});

test("without an answer the outcome is unknown and nothing is repeated", async () => {
  await open(detail());
  onPost(RELEASE, () => HttpResponse.error());
  await press("Release…");
  await press("Yes, release and send");
  expect(await screen.findByRole("alert")).toHaveTextContent("It is not known whether");
  expect(await screen.findByRole("button", { name: "Decide again" })).toBeInTheDocument();
  expect(state.posts).toHaveLength(1);
});

test("a release whose sending was not queued can be repeated by the person", async () => {
  await open(detail());
  onPost(
    RELEASE,
    () => released(false),
    () => released(true),
  );
  await press("Release…");
  await press("Yes, release and send");
  await screen.findByText(/the sending is not queued yet/);
  await press("Close");
  await press("Release again");
  expect(await screen.findByText("The sending is queued.")).toBeInTheDocument();
  expect(state.posts.map(([, body]) => body)).toEqual(['{"comment":""}', "{}"]);
});

const sending = {
  drafts: [draft({ status: "released", delivery: { status: "sending", sent_at: null } })],
};

test("a sending without a result can be checked again", async () => {
  await open(detail(sending, null));
  expect(screen.getByText(/there is no result yet/)).toBeInTheDocument();
  expect(button("Release again")).not.toBeInTheDocument();
  onPost(RELEASE, () =>
    HttpResponse.json({ draft_id: DRAFT, status: "released", send_enqueued: true }),
  );
  await press("Check again");
  expect(await screen.findByText("The check is queued.")).toBeInTheDocument();
  expect(state.posts).toEqual([[RELEASE, "{}"]]);
});

test("a ticket that already says the reply may have gone out offers no check", async () => {
  show(detail({ ...sending, flags: ["reply_uncertain"] }, null), page);
  await screen.findByRole("region", { name: "Drafts" });
  expect(button("Check again")).not.toBeInTheDocument();
});

test("the release names the buyer's other messages that have no sent reply", async () => {
  const sent = { status: "sent", sent_at: null } as const;
  await open(
    detail({
      messages: [
        message({ id: "m-open", subject: "Where is <b>PO 7</b>?" }),
        message({ id: "m-answered", subject: "Answered" }),
        message({ id: "m-stranger", subject: "Stranger", from_ticket_buyer: false }),
        message({ id: "m-ours", subject: "Ours", direction: "outbound" }),
        message(),
      ],
      drafts: [
        draft({ id: "d-open", message_id: "m-open" }),
        draft({ id: "d-sent", message_id: "m-answered", status: "ready", delivery: sent }),
        draft(),
      ],
    }),
  );
  await press("Release…");
  const list = screen.getByRole("list", { name: "Messages without a sent reply" });
  expect(within(list).getAllByRole("listitem")).toHaveLength(1);
  expect(list).toHaveTextContent("Where is <b>PO 7</b>?");
  await press("Cancel");
  await press("Discard…");
  expect(screen.queryByRole("list", { name: "Messages without a sent reply" })).toBeNull();
});

test("a release with nothing else open shows no such list", async () => {
  await open(detail());
  await press("Release…");
  expect(screen.queryByRole("list", { name: "Messages without a sent reply" })).toBeNull();
});

test("a person who only looks is not disturbed when someone else decides", async () => {
  await open(detail(), lee);
  state.ticket = detail(
    { drafts: [draft({ status: "released", delivery: { status: "sent", sent_at: null } })] },
    null,
  );
  await act(async () => {
    window.dispatchEvent(new Event("visibilitychange"));
  });
  expect(await screen.findByRole("region", { name: "Drafts" })).toHaveTextContent("Sent");
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("the release names the address, as plain text with hidden characters marked", async () => {
  await open(detail({}, { to_addr: "<b>buyer</b>\u202E@example.com" }));
  await press("Release…");
  const confirmation = screen.getByRole("group", { name: "Release this reply?" });
  expect(confirmation).toHaveTextContent(
    "The reply goes to: <b>buyer</b>hidden: U+202E@example.com",
  );
  expect(confirmation.querySelector("b, a")).toBeNull();
  await press("Cancel");
  await press("Discard…");
  expect(screen.queryByText(/The reply goes to/)).not.toBeInTheDocument();
});

test("without an address there is no release, even if the API named no block", async () => {
  await open(detail({}, { to_addr: null }));
  expect(button("Release…")).toBeDisabled();
  expect(button("Release…")).toHaveAccessibleDescription(
    expect.stringContaining("There is no verified address to send it to."),
  );
  expect(button("Discard…")).toBeEnabled();
});

const readAgain = () =>
  act(async () => {
    window.dispatchEvent(new Event("visibilitychange"));
  });

test("another address locks the open release; the decision begins anew", async () => {
  await open(detail());
  onPost(RELEASE, released);
  await press("Release…");
  await userEvent.type(screen.getByLabelText(/Comment/), "to the first address");
  state.ticket = detail({}, { to_addr: "other@example.com" });
  await readAgain();
  expect(await screen.findByRole("alert")).toHaveTextContent("What you entered was not sent.");
  expect(button("Yes, release and send")).toBeDisabled();
  await press("Decide again");
  expect(screen.getByRole("group")).toHaveTextContent("The reply goes to: other@example.com");
  expect(screen.getByLabelText(/Comment/)).toHaveValue("");
  await press("Yes, release and send");
  await screen.findByText(/^Released\./);
  expect(state.posts).toEqual([[RELEASE, '{"comment":""}']]);
});

test("an address that is gone ends the open release; a discard does not depend on it", async () => {
  await open(detail());
  await press("Release…");
  state.ticket = detail({}, { to_addr: null });
  await readAgain();
  expect(await screen.findByRole("alert")).toHaveTextContent("nothing left to decide here");
  await press("Close");
  await press("Discard…");
  state.ticket = detail({}, { to_addr: "other@example.com" });
  await readAgain();
  await vi.waitFor(() => expect(screen.queryByText(/no verified address/)).toBeNull());
  expect(button("Yes, discard")).toBeEnabled();
});

test("a changed text is sent without the signature, and a promise can be confirmed", async () => {
  const ticket = detail({
    drafts: [draft({ body_text: "We are sorry.\n\n--\nAn AI wrote this.\nHarborline" })],
  });
  await open(ticket, sam);
  const amount = { amount_minor: 9600, currency: "EUR" };
  const finding = {
    check: "amount_mismatch",
    detail: "Nobody has approved it.",
    effect: "block",
    passage: "EUR 96.00",
    confirmable: amount,
  };
  onPost(RELEASE, () => refuse(422, "reply_text_rejected", { findings: [finding] }), released);
  await press("Release…");
  const text = screen.getByLabelText("Text of the reply");
  expect(text).toHaveValue("We are sorry.");
  await userEvent.clear(text);
  await userEvent.type(text, "We will credit EUR 96.00.");
  await press("Yes, release and send");
  await userEvent.click(await screen.findByRole("checkbox", { name: /I confirm EUR 96\.00/ }));
  await press("Yes, release and send");
  expect(await screen.findByText(/^Released\. The service checks/)).toBeInTheDocument();
  const reply_text = "We will credit EUR 96.00.";
  expect(state.posts.map(([, body]) => JSON.parse(body) as unknown)).toEqual([
    { comment: "", reply_text },
    { comment: "", reply_text, confirmed_amounts: [amount] },
  ]);
});

test("the check of a text shows what to change and that no model looked", async () => {
  await open(detail());
  onPost("reply-check", () =>
    HttpResponse.json({
      findings: [{ check: "x", detail: "Check the date.", effect: "warning", passage: null }],
      model_check: "not_checked",
      model_findings: [],
    }),
  );
  await press("Release…");
  await press("Check the text");
  expect(await screen.findByText("Check the date.")).toBeInTheDocument();
  expect(screen.getByText("Model check: not checked.")).toBeInTheDocument();
  await userEvent.type(screen.getByLabelText("Text of the reply"), " More.");
  expect(screen.queryByText("Check the date.")).not.toBeInTheDocument();
});
