import { screen, within } from "@testing-library/react";
import { http } from "msw";
import { beforeEach, expect, test, vi } from "vitest";

import type { ApprovalDetail, SignedInUser, TicketDetail } from "@/api/types";
import { offerFor } from "@/lib/approval-keys";

import { APPROVAL, detail, message, TICKET } from "../tickets/fixtures";
import { refuse } from "../tickets/page";
import { creditNote, decisionRow, fei, halfApproved, request, sam, verdict } from "./fixtures";
import { approvalApi, offered, press } from "./page";
import { route } from "./route";

vi.mock("next/navigation", async () => (await import("./route")).navigation());

const { show, server } = approvalApi();
const region = (name: string) => screen.findByRole("region", { name });

beforeEach(() => {
  route.approvalId = APPROVAL;
});

test("shows everything a decision needs", async () => {
  show(
    request({
      ticket_flags: ["cross_account_reference"],
      overdue: true,
      photos: [
        {
          attachment_id: TICKET,
          filename: "cups.jpg",
          summary: { category: "damage", description: "Broken cups in a carton" },
        },
        { attachment_id: APPROVAL, filename: "blurred.jpg", summary: null },
      ],
      draft_reply: {
        ...request().draft_reply!,
        findings: [{ check: "grounding", detail: "no source for a date", source: "code" }],
        citations: [
          {
            id: "kb:claims:3:2",
            kind: "kb",
            kb: { doc_id: "claims", version: "3", title: "Claims", section: ["Damage", "Proof"] },
          },
          {
            id: "kb:old:1:1",
            kind: "kb",
            kb: { doc_id: "old", version: "1", title: null, section: null },
          },
          { id: "tool:s1-c2", kind: "tool", kb: null },
        ],
      },
    }),
  );
  const actions = await region("Proposed actions");
  expect(actions).toHaveTextContent("Issue credit note for SO-2026-01842: EUR 1,150.00");
  expect(actions).toHaveTextContent("Claim idCLM-1");
  const policy = within(actions).getByRole("group", { name: "Policy verdict" });
  for (const text of [
    "Policy verdict: Needs approval",
    "CLM-SUPERVISOR-USD2000",
    "Above the automatic band",
    "Eligible amountEUR 1,150.00",
    "Days since delivery3",
    "Within windowYes",
    "Fx rate1.08",
  ]) {
    expect(policy).toHaveTextContent(text);
  }
  expect(await region("Your decision")).toHaveTextContent(
    "What an approval does: Step 2 of 2: issues a credit note of EUR 1,150.00.",
  );
  expect(await region("Risk")).toHaveTextContent("Refers to another account");
  expect(screen.getByText("Overdue")).toBeInTheDocument();
  const buyer = await region("What the buyer wrote");
  expect(await within(buyer).findByText("Twelve cups arrived broken.")).toBeInTheDocument();
  const evidence = await region("Evidence");
  const [cups, blurred] = within(evidence).getAllByRole("figure");
  expect(cups).toHaveTextContent(
    "cups.jpgDescription made by a model, may be wrong (damage):Broken cups in a carton",
  );
  expect(blurred).toHaveTextContent("blurred.jpgNo description");
  expect(within(cups!).getByRole("img")).toHaveAttribute(
    "src",
    `/v1/tickets/${TICKET}/attachments/${TICKET}/image`,
  );
  expect(evidence).toHaveTextContent("Our document: Claims / Damage / Proof, version 3");
  expect(evidence).toHaveTextContent("old, version 1 (this passage is not stored now)");
  expect(evidence).toHaveTextContent("Result of a lookup");
  expect(evidence).not.toHaveTextContent("tool:");
  const draft = await region("Draft reply");
  expect(draft).toHaveTextContent("We credit EUR 1,150.00.");
  expect(draft).toHaveTextContent("Grounding: no source for a date");
  expect(await region("Decisions so far")).toHaveTextContent("Nobody has decided anything yet.");
});

test("an edited amount, the proposed one and every decision are shown", async () => {
  show(
    halfApproved({
      revision: 2,
      actions: [creditNote(90000)],
      decisions: [
        decisionRow({ id: TICKET, user_name: "Kim", role_key: "supervisor" }),
        decisionRow({
          revision: 2,
          decision: "edit",
          comment: "2 cartons were repairable",
          edited_action: { action_index: 0, amount: { amount_minor: 90000, currency: "EUR" } },
        }),
      ],
    }),
  );
  const actions = await region("Proposed actions");
  expect(actions).toHaveTextContent("SO-2026-01842: EUR 900.00");
  expect(actions).toHaveTextContent("The agent proposed EUR 1,150.00.");
  expect(actions).toHaveTextContent("This verdict is on the proposed amount");
  const [, first, second] = within(await region("Decisions so far")).getAllByRole("row");
  expect(first).toHaveTextContent("KimApprovedsupervisor1 (earlier)");
  expect(second).toHaveTextContent("Changed the amount and approved: EUR 900.00");
  expect(second).toHaveTextContent("2 cartons were repairable");
  // Kim's key belongs to the earlier revision.
  expect(await region("Your decision")).toHaveTextContent("Given: finance by Fei");
  expect(await region("Your decision")).not.toHaveTextContent("no longer counts");
});

test("a key that lapsed is not shown as given", async () => {
  show(halfApproved({ keys_given: [], keys_missing: ["finance", "supervisor"] }));
  const mine = await region("Your decision");
  expect(mine).toHaveTextContent("Given: none.");
  expect(mine).toHaveTextContent("The finance key of Fei no longer counts.");
});

test("an example is labelled on the page", async () => {
  show(request({ ticket_flags: ["example"] }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Example, no agent run");
  await press("Approve…");
  const confirmation = screen.getByRole("group", { name: "Approve this?" });
  expect(confirmation).toHaveTextContent("Example, no agent run: nothing is carried out");
  expect(confirmation).not.toHaveTextContent("The agent then carries this out");
});

test("nested values of an action are readable rows, never JSON", async () => {
  const payload = {
    lines: [
      { sku: "85152", qty_affected: 144 },
      { sku: "22423", qty: 2, amount: { amount_minor: 1050, currency: "EUR" } },
      { sku: "21730\u202e", new_qty: 0, options: { gift_wrap: true, colours: ["red", "blue"] } },
    ],
    evidence_uris: ["photo-1", "photo-2"],
    delivery: { city: "Leeds", floor: null },
  };
  show(request({ actions: [{ ...creditNote(100), payload } as never], verdicts: [verdict()] }));
  const actions = await region("Proposed actions");
  const rows = within(actions)
    .getAllByRole("listitem")
    .map((row) => row.textContent);
  expect(rows).toEqual(
    expect.arrayContaining([
      "Article 85152, Quantity 144",
      "Article 22423, Quantity 2, Amount EUR 10.50",
      "Article 21730hidden: U+202E, New quantity 0, Options (Gift wrap Yes, Colours (red, blue))",
      "photo-1",
      "photo-2",
    ]),
  );
  expect(actions).toHaveTextContent("DeliveryCity Leeds, Floor none");
  expect(actions.textContent).not.toMatch(/[{}[\]"]/);
});

test("text from outside stays text, with hidden characters marked", async () => {
  const hostile = "<img src=x onerror=alert(1)>\u202e https://example.com/pay";
  const { container } = show(
    request({
      actions: [{ ...creditNote(100), rationale: hostile, payload: { description: hostile } }],
      verdicts: [verdict({ reasons: [hostile], computed: { note: hostile } })],
      photos: [
        {
          attachment_id: TICKET,
          filename: hostile,
          summary: { category: "other", description: hostile },
        },
      ],
      draft_reply: {
        ...request().draft_reply!,
        subject: hostile,
        body_text: hostile,
        citations: [{ id: `not_found:${hostile}`, kind: "not_found", kb: null }],
      },
      decisions: [decisionRow({ user_name: hostile, comment: hostile })],
    }),
    sam,
    detail({ messages: [message({ body_text: hostile, sender_verified: false })] }, null),
  );
  await within(await region("What the buyer wrote")).findByText("Unverified sender");
  const images = [...container.querySelectorAll("img")].map((image) => image.getAttribute("src"));
  expect(images).toEqual([`/v1/tickets/${TICKET}/attachments/${TICKET}/image`]); // the photo itself
  expect(await region("Evidence")).toHaveTextContent("Unverified sender");
  expect(container.textContent).not.toContain("\u202e");
  expect(container.textContent?.split("U+202E")).toHaveLength(13); // each of the 12 places
  for (const link of screen.getAllByRole("link")) {
    expect(link.getAttribute("href")).toMatch(/^\/(tickets|approvals)/);
  }
});

const gone: Partial<ApprovalDetail> = { status: "approved", keys_missing: [] };
const compliance: SignedInUser = { ...sam, roles: ["compliance"] };
const both: SignedInUser = { ...fei, roles: ["finance", "supervisor"] };
const taken = detail({ assignee: { user_id: sam.user_id, name: "Sam" } }, null);
const other = detail({ assignee: { user_id: fei.user_id, name: "Fei" } }, null);
type Case = [
  string,
  SignedInUser,
  ApprovalDetail,
  TicketDetail | undefined,
  boolean,
  boolean,
  RegExp,
];
test.each<Case>([
  ["the missing role", sam, request(), undefined, true, true, /^null$/],
  ["another role", fei, request(), undefined, false, false, /no key of your role/],
  ["a role that only reads", compliance, request(), undefined, false, false, /not decide it/],
  ["an ended request", sam, request(gone), undefined, false, false, /not waiting/],
  [
    "who took the ticket",
    sam,
    request(),
    taken,
    false,
    false,
    /^You took this ticket over, so you cannot approve\.$/,
  ],
  ["others when somebody took it", sam, request(), other, true, true, /^null$/],
  [
    "who gave a key",
    fei,
    halfApproved(),
    undefined,
    false,
    true,
    /A different person must give the next one\.$/,
  ],
  ["one person with both roles", both, halfApproved(), undefined, false, true, /different person/],
  [
    "whose key was only for an earlier revision",
    fei,
    request({
      revision: 2,
      approvers_required: ["finance"],
      keys_missing: ["finance"],
      decisions: [decisionRow()],
    }),
    undefined,
    true,
    true,
    /^null$/,
  ],
  [
    "an amount that is not readable",
    sam,
    request({ actions: [creditNote(2 ** 53)] }),
    undefined,
    false,
    true,
    /cannot be read/,
  ],
])("what is offered: %s", (_name, user, approval, ticket, approve, change, note) => {
  const offer = offerFor(user, approval, ticket);
  expect(offer).toMatchObject({ approve, change });
  expect(String(offer.note)).toMatch(note);
});

test("whoever took the ticket over reads why nothing is offered", async () => {
  show(request(), sam, taken);
  await screen.findByText("You took this ticket over, so you cannot approve.");
  expect(offered("Approve…")).toBe(false);
  expect(offered("Reject…")).toBe(false);
});

test("a message that cannot be loaded is said, and the rest stays", async () => {
  show(request());
  server.use(http.get(`/v1/tickets/${TICKET}`, () => refuse(404, "not_found")));
  expect(await screen.findByText("The message could not be loaded")).toBeInTheDocument();
  expect(await region("Proposed actions")).toBeInTheDocument();
});

test.each([
  ["a request that is not there", APPROVAL, 404, "not_found", "This request does not exist"],
  ["an address that is not an id", "..%2Fx", 404, "not_found", "This request does not exist"],
  ["a role that may not read", APPROVAL, 403, "role_not_permitted", "Your role does not permit"],
])("%s", async (_name, id, status, code, text) => {
  route.approvalId = id;
  show(request());
  server.use(http.get(`/v1/approvals/${APPROVAL}`, () => refuse(status, code)));
  expect(await screen.findByText(new RegExp(text))).toBeInTheDocument();
});
