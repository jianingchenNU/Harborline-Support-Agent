import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";

import type { ApprovalDetail, DecisionBody, SignedInUser, TicketDetail } from "@/api/types";
import { ApprovalView } from "@/components/approvals/approval-view";

import { mockApi } from "../server-stub";
import { APPROVAL, detail, sam, TICKET } from "../tickets/fixtures";
import { showAs } from "../tickets/page";

/** The API as one approval that a test changes; the body of every decision is recorded. */
export function approvalApi() {
  const server = mockApi();
  const state = {
    approval: null as ApprovalDetail | null,
    ticket: null as TicketDetail | null,
    readable: true,
    sent: [] as DecisionBody[],
  };
  return {
    server,
    state,
    show(approval: ApprovalDetail, user: SignedInUser = sam, ticket = detail({}, null)) {
      Object.assign(state, { approval, ticket, readable: true, sent: [] });
      server.use(
        http.get(`/v1/approvals/${APPROVAL}`, () =>
          state.readable ? HttpResponse.json(state.approval) : HttpResponse.error(),
        ),
        http.get(`/v1/tickets/${TICKET}`, () => HttpResponse.json(state.ticket)),
      );
      return showAs(user, <ApprovalView />);
    },
    /** Answers the decision with each answer once, then with the last one. */
    onDecision(...answers: (() => Response)[]) {
      server.use(
        http.post(`/v1/approvals/${APPROVAL}/decision`, async ({ request }) => {
          state.sent.push((await request.json()) as DecisionBody);
          const answer = answers.length > 1 ? answers.shift() : answers[0];
          return answer ? answer() : HttpResponse.error();
        }),
      );
    },
  };
}

export const button = (name: string) => screen.findByRole("button", { name });
export const press = async (name: string) => userEvent.click(await button(name));
export const offered = (name: string) => screen.queryByRole("button", { name }) !== null;
