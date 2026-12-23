import { render } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import type { ReactElement } from "react";

import { UserContext } from "@/api/session";
import type { SignedInUser, TicketDetail } from "@/api/types";
import { Providers } from "@/components/providers";

import { mockApi } from "../server-stub";
import { lee, TICKET } from "./fixtures";

/** The API as one ticket that a test changes; every POST is recorded. */
export function ticketApi() {
  const server = mockApi();
  const state = { ticket: null as TicketDetail | null, posts: [] as [string, string][] };
  return {
    server,
    state,
    show(ticket: TicketDetail, element: ReactElement, user: SignedInUser = lee) {
      state.ticket = ticket;
      state.posts = [];
      server.use(http.get(`/v1/tickets/${TICKET}`, () => HttpResponse.json(state.ticket)));
      return showAs(user, element);
    },
    /** Answers POST /v1/tickets/<id>/<path>, once per given answer, then with the last one. */
    onPost(path: string, ...answers: (() => Response)[]) {
      server.use(
        http.post(`/v1/tickets/${TICKET}/${path}`, async ({ request }) => {
          state.posts.push([path, await request.text()]);
          const answer = answers.length > 1 ? answers.shift() : answers[0];
          return answer ? answer() : HttpResponse.error();
        }),
      );
    },
  };
}

export function showAs(user: SignedInUser, element: ReactElement) {
  return render(<UserContext value={user}>{element}</UserContext>, { wrapper: Providers });
}

export const refuse = (status: number, error: string, details: object = {}) =>
  HttpResponse.json({ error, ...details }, { status });
