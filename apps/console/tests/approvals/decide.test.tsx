import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse } from "msw";
import { afterEach, expect, test, vi } from "vitest";

import type { DecisionResult } from "@/api/types";

import { APPROVAL } from "../tickets/fixtures";
import { refuse } from "../tickets/page";
import { creditNote, decisionRow, fei, halfApproved, request, sam, verdict } from "./fixtures";
import { approvalApi, button, offered, press } from "./page";

vi.mock("next/navigation", async () => (await import("./route")).navigation());

const { show, state, onDecision } = approvalApi();
const confirmation = () => screen.getByRole("group", { name: /\?$/ });
const answer = (result: DecisionResult) => () => HttpResponse.json(result);
const approved = (revision = 1): DecisionResult => ({
  approval_id: APPROVAL,
  status: "approved",
  revision,
  keys_missing: [],
  resume_enqueued: true,
});

afterEach(() => vi.useRealTimers());

async function typeEdit(amount: string, reason = "2 cartons were repairable") {
  await press("Change the amount…");
  await userEvent.type(screen.getByLabelText("New amount in EUR"), amount);
  if (reason) await userEvent.type(screen.getByLabelText("Reason"), reason);
  await press("Check the change");
}

test("approve names action, amount and currency, and sends the revision once", async () => {
  show(request({ revision: 4 }));
  onDecision(() => {
    state.approval = request({ revision: 4, status: "approved", keys_missing: [] });
    return HttpResponse.json(approved(4));
  });
  await press("Approve…");
  expect(confirmation()).toHaveTextContent("Issue credit note for SO-2026-01842: EUR 1,150.00");
  expect(state.sent).toEqual([]);
  await userEvent.dblClick(await button("Yes, approve"));
  expect(await screen.findByText("Approved. No key is missing.")).toBeInTheDocument();
  expect(state.sent).toEqual([{ decision: "approve", revision: 4, comment: "" }]);
  expect(offered("Yes, approve")).toBe(false);
  expect(offered("Approve…")).toBe(false);
});

test("the confirmation lists every action that one approval covers", async () => {
  const actions = [creditNote(115000), creditNote(2500, "JPY")];
  show(request({ actions, proposed_actions: actions, verdicts: [verdict(), verdict()] }));
  await press("Approve…");
  const lines = within(confirmation()).getAllByRole("listitem");
  expect(lines.map((line) => line.textContent)).toEqual([
    "Issue credit note for SO-2026-01842: EUR 1,150.00",
    "Issue credit note for SO-2026-01842: JPY 2,500",
  ]);
});

test("the second click of a double click does not confirm", async () => {
  show(request());
  onDecision(answer(approved()));
  await press("Approve…");
  const confirm = await button("Yes, approve");
  act(() => confirm.dispatchEvent(new MouseEvent("click", { bubbles: true, detail: 2 })));
  expect(offered("Yes, approve")).toBe(true);
  expect(state.sent).toEqual([]);
});

test("an edit sends integer minor units, after a second step that shows them", async () => {
  show(request());
  onDecision(answer(approved(2)));
  await typeEdit("900.5");
  expect(confirmation()).toHaveTextContent(
    "Issue credit note for SO-2026-01842: EUR 900.50 instead of EUR 1,150.00",
  );
  expect(state.sent).toEqual([]);
  await press("Yes, change and approve");
  await screen.findByText("Approved. No key is missing.");
  expect(state.sent).toEqual([
    {
      decision: "edit",
      revision: 1,
      comment: "2 cartons were repairable",
      edited_action: { action_index: 0, amount: { amount_minor: 90050, currency: "EUR" } },
    },
  ]);
});

test("an amount above the proposal or without a reason goes no further", async () => {
  show(request());
  await typeEdit("2000", "");
  const amount = screen.getByLabelText("New amount in EUR");
  expect(amount).toHaveAccessibleDescription(
    "The amount may be at most EUR 1,150.00, as proposed.",
  );
  expect(amount).toBeInvalid();
  expect(screen.getByLabelText("Reason")).toHaveAccessibleDescription(
    "Give a reason for the change.",
  );
  expect(offered("Yes, change and approve")).toBe(false);
});

test("with several amounts the edit names and sends the chosen one", async () => {
  const actions = [creditNote(115000), creditNote(70000)];
  show(request({ actions, proposed_actions: actions, verdicts: [verdict(), verdict()] }));
  onDecision(answer(approved(2)));
  await press("Change the amount…");
  await userEvent.type(screen.getByLabelText("New amount in EUR"), "800");
  await userEvent.selectOptions(screen.getByLabelText("Action"), "1");
  expect(screen.getByLabelText("New amount in EUR")).toHaveValue(""); // typed for the other one
  await userEvent.type(screen.getByLabelText("New amount in EUR"), "600");
  await userEvent.type(screen.getByLabelText("Reason"), "repairable");
  await press("Check the change");
  const lines = within(confirmation()).getAllByRole("listitem");
  expect(lines[0]).toHaveTextContent(/EUR 1,150\.00$/);
  expect(lines[1]).toHaveTextContent("EUR 600.00 instead of EUR 700.00");
  await press("Yes, change and approve");
  await waitFor(() => expect(state.sent).toHaveLength(1));
  expect(state.sent[0]?.edited_action).toEqual({
    action_index: 1,
    amount: { amount_minor: 60000, currency: "EUR" },
  });
});

test("a refused amount can be corrected; the rules are named", async () => {
  show(request());
  onDecision(
    () =>
      refuse(422, "edit_rejected_by_policy", {
        decision: "reject",
        rule_ids: ["CLM-MIN", "<b>no rule</b>"],
      }),
    answer(approved(2)),
  );
  await typeEdit("900");
  await press("Yes, change and approve");
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The policy does not allow this amount. Rules: CLM-MIN.",
  );
  await press("Back");
  const amount = screen.getByLabelText("New amount in EUR");
  expect(amount).toHaveValue("900");
  await userEvent.type(amount, ".10");
  await press("Check the change");
  await press("Yes, change and approve");
  await waitFor(() => expect(state.sent).toHaveLength(2));
  expect(state.sent[1]?.edited_action?.amount.amount_minor).toBe(90010);
});

test("a rejection needs a reason", async () => {
  show(request());
  onDecision(answer({ approval_id: APPROVAL, status: "rejected", resume_enqueued: true }));
  await press("Reject…");
  expect(confirmation()).toHaveTextContent("EUR 1,150.00");
  await userEvent.type(screen.getByLabelText("Reason"), "  ");
  await press("Yes, reject");
  expect(screen.getByLabelText("Reason")).toHaveAccessibleDescription(
    "Give a reason for the rejection.",
  );
  expect(state.sent).toEqual([]);
  await userEvent.type(screen.getByLabelText("Reason"), "packaging damage only");
  await press("Yes, reject");
  expect(await screen.findByText(/^Rejected\./)).toBeInTheDocument();
  expect(state.sent).toEqual([
    { decision: "reject", revision: 1, comment: "packaging damage only" },
  ]);
});

test("a takeover says what it ends, and a job that is not queued is no reason to repeat", async () => {
  show(request());
  onDecision(answer({ approval_id: APPROVAL, status: "taken_over", resume_enqueued: false }));
  await press("Take over…");
  expect(confirmation()).toHaveTextContent("you can no longer approve anything on it");
  await press("Yes, take over");
  expect(await screen.findByText(/do not decide again/)).toBeInTheDocument();
  expect(state.sent).toEqual([{ decision: "takeover", revision: 1, comment: "" }]);
});

test("a stale revision locks, reloads, and needs a new decision on the new amount", async () => {
  show(request());
  onDecision(
    () => {
      state.approval = request({
        revision: 2,
        actions: [creditNote(90000)],
        approvers_required: ["finance", "supervisor"],
        keys_given: ["finance"],
        decisions: [decisionRow({ revision: 2, decision: "edit" })],
      });
      return refuse(409, "stale_revision", { revision: 2 });
    },
    answer(approved(2)),
  );
  await press("Approve…");
  await userEvent.type(screen.getByLabelText("Comment (optional)"), "fine");
  await press("Yes, approve");

  await button("Decide again");
  expect(screen.getByRole("alert")).toHaveTextContent("Your decision was not recorded.");
  expect(await button("Yes, approve")).toBeDisabled();
  await userEvent.click(await button("Yes, approve"));
  expect(state.sent).toHaveLength(1);

  await press("Decide again");
  expect(offered("Yes, approve")).toBe(false);
  await press("Approve…");
  expect(confirmation()).toHaveTextContent("EUR 900.00");
  expect(screen.getByLabelText("Comment (optional)")).toHaveValue("");
  await press("Yes, approve");
  await waitFor(() => expect(state.sent).toHaveLength(2));
  expect(state.sent.map(({ revision }) => revision)).toEqual([1, 2]);
});

test.each([
  ["revision", request({ revision: 2, actions: [creditNote(90000)] })],
  ["draft reply", request({ draft_reply: { ...request().draft_reply!, draft_id: APPROVAL } })],
  ["flags", request({ ticket_flags: ["cross_account_reference"] })],
])("another %s that arrives during the confirmation locks it", async (_name, next) => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  show(request());
  await press("Approve…");
  state.approval = next;
  await act(() => vi.advanceTimersByTimeAsync(5_100)); // the next poll
  expect(await screen.findByText("What you entered was not sent.")).toBeInTheDocument();
  expect(await button("Yes, approve")).toBeDisabled();
  await press("Decide again");
  expect(await button("Approve…")).toBeEnabled();
  expect(state.sent).toEqual([]);
});

test.each([
  ["not_pending", { status: "rejected" }, "no longer waiting for a decision"],
  ["ticket_not_actionable", {}, "This ticket is held back"],
])("409 %s is explained and nothing is repeated", async (code, details, text) => {
  show(request());
  onDecision(() => {
    if (code === "not_pending") state.approval = request({ status: "rejected" });
    return refuse(409, code, details);
  });
  await press("Approve…");
  await press("Yes, approve");
  await button(code === "not_pending" ? "Close" : "Decide again");
  expect(screen.getByRole("alert")).toHaveTextContent(text);
  expect(state.sent).toHaveLength(1);
  if (code === "not_pending") {
    await press("Close");
    expect(offered("Approve…")).toBe(false);
  }
});

test.each([
  ["no answer", () => HttpResponse.error(), "The service did not answer."],
  ["a plain 500", () => new HttpResponse("error", { status: 500 }), "The service has a problem."],
  ["mint_failed", () => refuse(500, "mint_failed"), "The approval could not be signed."],
  ["mint_refused", () => refuse(500, "mint_refused"), "The service refused to sign the approval."],
  ["an empty 200", () => new HttpResponse(null, { status: 200 }), "Nothing is sent by itself."],
  ["a 200 without a status", () => HttpResponse.json({}), "Nothing is sent by itself."],
])("after %s the outcome is called unknown and nothing is repeated", async (_name, make, text) => {
  show(request());
  onDecision(make);
  await press("Approve…");
  await press("Yes, approve");
  await button("Decide again");
  expect(screen.getByRole("alert")).toHaveTextContent(
    "It is not known whether your decision counted",
  );
  expect(screen.getByRole("alert")).toHaveTextContent(text);
  expect(await button("Yes, approve")).toBeDisabled();
  expect(state.sent).toHaveLength(1);
});

test("after an unknown outcome the state must be read before anything can be decided", async () => {
  show(request());
  onDecision(() => {
    state.readable = false;
    return HttpResponse.error();
  });
  await press("Approve…");
  await press("Yes, approve");
  const again = await screen.findByRole("button", { name: "Load again" }, { timeout: 9_000 });
  expect(offered("Decide again")).toBe(false);
  // The decision had counted after all: the reload shows it and offers no second one.
  state.approval = request({ status: "approved", keys_given: ["supervisor"], keys_missing: [] });
  state.readable = true;
  await userEvent.click(again);
  await press("Close");
  expect(offered("Approve…")).toBe(false);
  expect(state.sent).toHaveLength(1);
}, 15_000);

test.each([
  [403, "requester_cannot_approve", "so you cannot approve"],
  [403, "distinct_approvers_required", "A different person must give the next one."],
  [403, "no_missing_key_for_role", "No key of your role is missing"],
  [403, "role_not_permitted", "Your role does not permit this."],
  [403, "origin_not_allowed", "Open the console at its own address"],
  [404, "not_found", "This does not exist."],
  [422, "validation_error", "did not accept the input"],
  [422, "edit_exceeds_proposed_amount", "higher than the proposed amount"],
])("%d %s is explained", async (status, code, text) => {
  show(request());
  onDecision(() => refuse(status, code));
  await press("Approve…");
  await press("Yes, approve");
  expect(await screen.findByRole("alert")).toHaveTextContent(text);
  expect(state.sent).toHaveLength(1);
});

test("the first of two keys: who and when, then a different person is needed", async () => {
  show(
    request({
      approvers_required: ["finance", "supervisor"],
      keys_missing: ["finance", "supervisor"],
    }),
    fei,
  );
  onDecision(() => {
    state.approval = halfApproved();
    return HttpResponse.json({
      approval_id: APPROVAL,
      status: "awaiting_approval",
      revision: 1,
      keys_missing: ["supervisor"],
    });
  });
  const mine = await screen.findByRole("region", { name: "Your decision" });
  expect(mine).toHaveTextContent(
    "Needs: finance, supervisor.Given: none.Missing: finance, supervisor.",
  );
  await press("Approve…");
  expect(confirmation()).toHaveTextContent("You give one key. A different person must give");
  await press("Yes, approve");
  expect(await screen.findByText(/Your key is recorded\. Missing: supervisor\./)).toBeVisible();
  await waitFor(() =>
    expect(mine).toHaveTextContent(
      "Needs: finance, supervisor.Given: finance by Fei, 08 Dec 2026, 10:42 UTC.Missing: supervisor.",
    ),
  );
  await press("Make another decision…");
  expect(mine).toHaveTextContent("A different person must give the next one.");
  expect(offered("Approve…")).toBe(false);
  expect(offered("Reject…")).toBe(true);
});

test("the second person gives the last key", async () => {
  show(halfApproved(), sam);
  await press("Approve…");
  expect(confirmation()).toHaveTextContent("You give the last missing key.");
  await press("Cancel");
  await typeEdit("900");
  expect(confirmation()).toHaveTextContent("the keys given so far no longer count");
});

test("the form goes when somebody else gives the key first", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  show(
    request({
      approvers_required: ["finance", "supervisor"],
      keys_missing: ["finance", "supervisor"],
    }),
  );
  await press("Approve…");
  const other = decisionRow({ role_key: "supervisor", user_name: "Kim" });
  state.approval = halfApproved({
    keys_given: ["supervisor"],
    keys_missing: ["finance"],
    decisions: [other],
  });
  await act(() => vi.advanceTimersByTimeAsync(5_100));
  expect(await screen.findByText("The key of your role has been given.")).toBeInTheDocument();
  expect(offered("Yes, approve")).toBe(false);
});

test("the reply can be changed with the last approval", async () => {
  show(request());
  onDecision(answer(approved()));
  await press("Approve…");
  await userEvent.type(screen.getByLabelText("Text of the reply"), " Sorry again.");
  await press("Yes, approve");
  expect(await screen.findByText("Approved. No key is missing.")).toBeInTheDocument();
  expect(state.sent).toEqual([
    {
      decision: "approve",
      revision: 1,
      comment: "",
      reply_text: "We credit EUR 1,150.00. Sorry again.",
    },
  ]);
});

test("step 1 of a claim offers no text and says when it can be changed", async () => {
  const claim = { ...creditNote(115000), follow_up: "money" as const };
  show(request({ actions: [claim], proposed_actions: [claim] }));
  await press("Approve…");
  expect(screen.getByText(/can be changed at the last step/)).toBeInTheDocument();
  expect(screen.queryByLabelText("Text of the reply")).not.toBeInTheDocument();
});
