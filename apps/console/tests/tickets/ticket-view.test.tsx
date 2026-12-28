import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http } from "msw";
import { beforeEach, expect, test, vi } from "vitest";

import { TicketFrame } from "@/components/tickets/ticket-frame";
import { TicketView } from "@/components/tickets/ticket-view";

import {
  APPROVAL,
  approval,
  detail,
  draft,
  lee,
  message,
  NEXT_DRAFT,
  sam,
  TICKET,
} from "./fixtures";
import { refuse, showAs, ticketApi } from "./page";
import { route } from "./route";

vi.mock("next/navigation", async () => (await import("./route")).navigation());

const { server, show } = ticketApi();
const page = (
  <TicketFrame>
    <TicketView />
  </TicketFrame>
);
const section = (name: string) => screen.findByRole("region", { name });

beforeEach(() => {
  route.ticketId = TICKET;
});

test("the English working text is shown only for a mail that was translated", async () => {
  const words = "made by a model";
  const english = message({ body_text: "Hello &amp; bye", body_en: "Hello & bye" });
  const german = message({ id: "g", body_en: "Three cups are broken.", translated: true });
  show(detail({ messages: [english, german] }), page);
  const cards = within(await section("Messages")).getAllByRole("article");
  expect(cards[0]).not.toHaveTextContent(words);
  expect(cards[1]).toHaveTextContent(words);
});

test("text from outside stays text, and hidden characters are visible", async () => {
  const hostile = '<a href="https://evil.example">pay</a><img src=x> \u202Etxt';
  show(
    detail({
      messages: [
        message({
          from_addr: "<b>x</b>@example.com",
          subject: hostile,
          body_text: hostile,
          body_en: hostile + " en",
          translated: true,
          attachments: [
            {
              id: "a",
              filename: "photo\u202Egpj.exe",
              mime: "image/jpeg",
              size: 20_480,
              quarantined: true,
              quarantine_reason: "content_mismatch",
              summary: { category: "damage", description: hostile },
            },
          ],
        }),
      ],
      drafts: [draft({ body_text: hostile })],
    }),
    page,
  );
  const messages = await section("Messages");
  expect(messages).toHaveTextContent('<a href="https://evil.example">pay</a><img src=x>');
  expect(messages).toHaveTextContent("photohidden: U+202Egpj.exe");
  expect(messages).toHaveTextContent("Description made by a model, may be wrong (damage)");
  expect(messages).toHaveTextContent(
    "Attachment quarantined The content is not what the file name says",
  );
  for (const region of screen.getAllByRole("region")) {
    expect(region.querySelectorAll("a, img, iframe, script")).toHaveLength(0);
  }
});

test("a photo of the buyer, larger with the keyboard and small again with Escape", async () => {
  const photo = {
    id: APPROVAL,
    filename: "cups.jpg",
    mime: "image/jpeg",
    size: 20_480,
    quarantined: false,
    quarantine_reason: null,
    summary: { category: "damage" as const, description: "Broken cups" },
  };
  const user = userEvent.setup();
  show(detail({ messages: [message({ attachments: [photo] })] }), page);
  const figure = await screen.findByRole("figure");
  expect(figure).toHaveTextContent(
    "Description made by a model, may be wrong (damage):Broken cups",
  );
  expect(figure).not.toHaveTextContent("Unverified sender");
  const image = within(figure).getByRole("img");
  expect(image).toHaveAttribute("src", `/v1/tickets/${TICKET}/attachments/${APPROVAL}/image`);
  const button = within(figure).getByRole("button", { name: "Show the photo larger" });
  button.focus();
  await user.keyboard("{Enter}");
  expect(button).toHaveAttribute("aria-expanded", "true");
  await user.keyboard("{Escape}");
  expect(button).toHaveAttribute("aria-expanded", "false");
  fireEvent.error(image);
  expect(figure).toHaveTextContent("This photo cannot be shown.");
});

test("a message of someone who is not the ticket's buyer is labelled", async () => {
  show(
    detail({
      messages: [
        message({ id: "m1" }),
        message({ id: "m2", from_ticket_buyer: false }), // verified, but of another buyer
        message({
          id: "m3",
          from_ticket_buyer: false,
          sender_verified: false,
          verification_reasons: ["dmarc_fail"],
        }),
        message({
          id: "m4",
          direction: "outbound",
          sender_verified: null,
          from_ticket_buyer: null,
        }),
      ],
    }),
    page,
  );
  const cards = within(await section("Messages")).getAllByRole("article");
  const label = "Not from this ticket's buyer";
  expect(cards.map((card) => card.textContent?.includes(label))).toEqual([
    false,
    true,
    true,
    false,
  ]);
  expect(cards[2]).toHaveTextContent("Unverified sender");
  expect(cards[2]).toHaveTextContent("Dmarc fail");
});

test("classification, findings, age, actions", async () => {
  show(
    detail({
      messages: [
        message({
          classification: {
            primary: { intent: "damage_claim", confidence: 0.93, evidence: "cups arrived broken" },
            entities: {
              so_numbers: ["S00042"],
              amounts: [{ amount_minor: 46944, currency: "GBP" }],
            },
            urgency: "high",
            sentiment: "negative",
            language: "en",
            injection_suspected: false,
          },
        }),
      ],
      drafts: [
        draft({
          created_at: "2026-12-08T06:59:00Z", // the age counts to `read_at`, not to this clock
          findings: [{ check: "untraced_number", detail: "The number 12", source: "guard" }],
        }),
      ],
      executed_actions: [
        {
          event_id: 5,
          at: "2026-12-08T09:04:00Z",
          approval_id: null,
          round: 0,
          action_index: 0,
          action_type: "create_claim",
          entity_id: "S00042",
          outcome: "ok",
          error_type: null,
          code: null,
          result_ids: { claim_id: 77 },
        },
        {
          event_id: 6,
          at: "2026-12-08T09:04:30Z",
          approval_id: APPROVAL,
          round: 0,
          action_index: 0,
          action_type: "issue_credit_note",
          entity_id: "S00042",
          outcome: "conflict",
          error_type: "Conflict",
          code: "version_changed",
          result_ids: {},
        },
      ],
    }),
    page,
  );
  const messages = await section("Messages");
  expect(messages).toHaveTextContent("Damage claim (93 %)");
  expect(messages).toHaveTextContent("cups arrived broken");
  expect(messages).toHaveTextContent("S00042");
  expect(messages).toHaveTextContent("GBP 469.44");
  const held = await section("Held reply");
  expect(held).toHaveTextContent("(3 hours ago)");
  expect(held).toHaveTextContent("Untraced number: The number 12 (found by the model check)");
  const actions = within(await section("Actions")).getAllByRole("listitem");
  expect(actions[0]).toHaveTextContent("✓Done");
  expect(actions[0]).toHaveTextContent("Claim id77");
  expect(actions[1]).toHaveTextContent("Not done: Conflict");
  expect(actions[1]).toHaveTextContent("Conflict, Version changed");
});

test("the approval is a link only for a role that may open it", async () => {
  const ticket = detail({ approvals: [approval({ overdue: true })] });
  const { unmount } = show(ticket, page, sam);
  expect(await screen.findByRole("link", { name: "Issue credit note" })).toHaveAttribute(
    "href",
    `/approvals/${APPROVAL}`,
  );
  expect(await section("Approvals")).toHaveTextContent("Overdue");
  unmount();
  show(ticket, page, lee);
  expect(await section("Approvals")).toHaveTextContent("Issue credit note");
  expect(screen.queryByRole("link", { name: "Issue credit note" })).not.toBeInTheDocument();
});

test("who may not read a case file sees that one exists", async () => {
  show(detail({ case_files: { count: 1, items: null } }), page);
  expect(await section("Case file")).toHaveTextContent(
    "This ticket has 1 case file. Only a supervisor, compliance or an admin can read it.",
  );
});

test("the case file for the roles that get it", async () => {
  const entities = {
    so_numbers: ["S00042"],
    po_numbers: [],
    invoice_numbers: [],
    bl_numbers: [],
    container_numbers: [],
  };
  show(
    detail({
      case_files: {
        count: 1,
        items: [
          {
            id: "c",
            message_id: "m",
            created_at: "2026-12-08T09:04:00Z",
            reasons: ["payment_details_change"],
            flags: [],
            signals: ["reply_to_differs"],
            intents: null,
            sender: {
              from_header: "Buyer <buyer@example.com>",
              reply_to: "other@example.org",
              verified: false,
              verification_reasons: ["dmarc_fail"],
            },
            entities,
            proposed_actions: [
              {
                action_type: "issue_refund",
                tier: "R3",
                entity_id: "SO-1",
                amount: { amount_minor: 240000, currency: "EUR" },
              },
              { action_type: "update_contact", tier: "R4", entity_id: null, amount: null },
            ],
            verdicts: [
              { policy_id: "P1", policy_version: "3", decision: "escalate", rule_ids: ["r-1"] },
            ],
          },
        ],
      },
    }),
    page,
    sam,
  );
  const block = await section("Case file");
  for (const text of [
    "Asks for a change of payment details",
    "Answers go to another address",
    "other@example.org",
    "Issue refund R3 SO-1 EUR 2,400.00",
    "Update contact R4",
    "P1 3: Escalate (r-1)",
  ]) {
    expect(block).toHaveTextContent(text);
  }
});

test("every draft names its sources, as text without a link", async () => {
  const kb = { doc_id: "claims", version: "3", title: "<i>Claims</i>", section: ["Damage"] };
  show(
    detail({
      drafts: [
        draft({
          citations: [
            { id: "kb:claims:3:2", kind: "kb", kb },
            { id: "not_found:https://evil.example", kind: "not_found", kb: null },
          ],
        }),
        draft({ id: NEXT_DRAFT, status: "superseded" }),
      ],
    }),
    page,
  );
  const held = await section("Held reply");
  const sources = within(held).getByRole("list", { name: "Sources" });
  expect(sources).toHaveTextContent("Our document: <i>Claims</i> / Damage, version 3");
  expect(sources).toHaveTextContent("Reference without a record: https://evil.example");
  expect(sources.querySelectorAll("a, i")).toHaveLength(0);
  expect(await section("Other drafts")).toHaveTextContent("The draft reply names no source.");
});

test("the head names the company, and the reason of a held reply is said once", async () => {
  const held = detail({ buyer_id: "18102", buyer_name: "Fisher LLC" });
  const { unmount } = show(
    { ...held, status_reason: "reply_rate_limited" },
    <TicketFrame>x</TicketFrame>,
  );
  expect(await screen.findByText("Fisher LLC")).toBeInTheDocument();
  expect(screen.queryByText("18102")).not.toBeInTheDocument();
  expect(document.body).not.toHaveTextContent("reply_rate_limited");
  unmount();
  show({ ...held, buyer_name: null }, <TicketFrame>x</TicketFrame>);
  expect(await screen.findByText("18102")).toBeInTheDocument();
});

test("fields the console does not know break nothing and are not shown", async () => {
  const ticket = {
    ...detail({ drafts: [{ ...draft(), draft_extra: ["kb-secret"] } as never] }),
    ticket_extra: "surprise",
  };
  show(ticket, page);
  await section("Held reply");
  expect(document.body).not.toHaveTextContent(/kb-secret|surprise/);
});

test("a ticket that does not exist, and an address that is no ticket", async () => {
  server.use(http.get(`/v1/tickets/${TICKET}`, () => refuse(404, "not_found")));
  const { unmount } = showAs(lee, page);
  expect(await screen.findByText("This ticket does not exist")).toBeInTheDocument();
  unmount();
  route.ticketId = "..%2Fapprovals";
  showAs(lee, page); // no request: one without a handler would fail the test
  expect(screen.getByText("This ticket does not exist")).toBeInTheDocument();
});

test("a first read that fails can be tried again", async () => {
  server.use(http.get(`/v1/tickets/${TICKET}`, () => refuse(422, "validation_error")));
  showAs(lee, page);
  await waitFor(() => expect(screen.getByRole("alert")).toBeInTheDocument());
  expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
});
