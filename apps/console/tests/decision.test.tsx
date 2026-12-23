import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeEach, expect, test } from "vitest";

import { api } from "@/api/client";
import { ConflictNotice } from "@/components/conflict-notice";
import { useDecision } from "@/hooks/use-decision";
import { reloadPaths, usePolledQuery } from "@/hooks/use-polled-query";

import { renderWithClient } from "./helpers";
import { mockApi } from "./server-stub";

const server = mockApi();
let revision = 1;
let readable = true;
let sent: unknown[] = [];

/** The shape of an approval page: data, one form, the notice. */
function Page() {
  const { data } = usePolledQuery<{ revision: number }>("/v1/approvals/a1");
  return data ? <Form revision={data.revision} /> : null;
}

function Form({ revision }: { revision: number }) {
  const decision = useDecision({
    version: revision,
    send: (comment: string, version) =>
      api("POST", "/v1/approvals/a1/decision", { body: { comment, revision: version } }),
    reload: ["/v1/approvals"],
  });
  return (
    <>
      <p>{`revision ${revision}, ${decision.state.status}`}</p>
      <ConflictNotice decision={decision} />
      <form
        key={decision.formKey}
        onSubmit={(event) => {
          event.preventDefault();
          void decision.decide(new FormData(event.currentTarget).get("comment") as string);
        }}
      >
        <input name="comment" aria-label="Comment" readOnly={decision.locked} />
        <button disabled={decision.locked}>Approve</button>
      </form>
    </>
  );
}

const answerWith = (...answers: (() => Response)[]) =>
  server.use(
    http.post("/v1/approvals/a1/decision", async ({ request }) => {
      sent.push(await request.json());
      return (answers.shift() ?? (() => HttpResponse.json({ status: "approved" })))();
    }),
  );

const approve = () => screen.getByRole("button", { name: "Approve" });

beforeEach(() => {
  revision = 1;
  readable = true;
  sent = [];
  server.use(
    http.get("/v1/approvals/a1", () =>
      readable
        ? HttpResponse.json({ revision })
        : HttpResponse.json({ error: "not_found" }, { status: 404 }),
    ),
  );
});

async function open() {
  const view = renderWithClient(<Page />);
  await screen.findByText("revision 1, ready");
  return view;
}

test("a decision is sent once, with the revision on screen", async () => {
  answerWith();
  await open();
  await userEvent.type(screen.getByLabelText("Comment"), "fine");
  await userEvent.dblClick(approve());
  await screen.findByText("revision 1, done");
  expect(sent).toEqual([{ comment: "fine", revision: 1 }]);
  expect(approve()).toBeDisabled();
});

test("a conflict locks, loads the new revision, and sends nothing by itself", async () => {
  answerWith(() => {
    revision = 2;
    return HttpResponse.json({ error: "stale_revision", revision: 2 }, { status: 409 });
  });
  await open();
  await userEvent.type(screen.getByLabelText("Comment"), "fine");
  await userEvent.click(approve());

  await screen.findByText("revision 2, stale");
  expect(await screen.findByRole("alert")).toHaveTextContent("The request was changed.");
  expect(approve()).toBeDisabled();
  await userEvent.click(await screen.findByRole("button", { name: "Decide again" }));
  expect(screen.getByLabelText("Comment")).toHaveValue("");
  expect(sent).toHaveLength(1);

  await userEvent.click(approve());
  await screen.findByText("revision 2, done");
  expect(sent[1]).toEqual({ comment: "", revision: 2 });
});

test("a newer revision that arrives while the form is open locks it", async () => {
  answerWith();
  const { client } = await open();
  revision = 2;
  await act(() => reloadPaths(client, ["/v1/approvals"]));
  await screen.findByText("revision 2, stale");
  expect(screen.getByRole("alert")).toHaveTextContent("What you entered was not sent.");
  expect(approve()).toBeDisabled();
  await userEvent.click(screen.getByRole("button", { name: "Decide again" }));
  expect(approve()).toBeEnabled();
  expect(sent).toEqual([]);
});

test.each([
  ["no answer", () => HttpResponse.error()],
  ["a server error", () => HttpResponse.json({ error: "resume_failed" }, { status: 500 })],
  ["an unreadable success", () => new HttpResponse("<html>")],
])("after %s the outcome is called unknown and nothing is repeated", async (_name, answer) => {
  answerWith(answer);
  await open();
  await userEvent.click(approve());
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "It is not known whether your decision counted",
  );
  await screen.findByRole("button", { name: "Decide again" });
  expect(approve()).toBeDisabled();
  expect(sent).toHaveLength(1);
});

test("deciding again needs the current state first", async () => {
  answerWith(() => {
    readable = false;
    return HttpResponse.json({ error: "not_pending", status: "approved" }, { status: 409 });
  });
  await open();
  await userEvent.click(approve());
  const again = await screen.findByRole("button", { name: "Load again" });
  expect(screen.queryByRole("button", { name: "Decide again" })).not.toBeInTheDocument();
  readable = true;
  await userEvent.click(again);
  await screen.findByRole("button", { name: "Decide again" });
  expect(sent).toHaveLength(1);
});

test("a refused input can be corrected in the same form", async () => {
  answerWith(() => HttpResponse.json({ error: "validation_error" }, { status: 422 }));
  await open();
  await userEvent.type(screen.getByLabelText("Comment"), "long");
  await userEvent.click(approve());
  expect(await screen.findByRole("alert")).toHaveTextContent("did not accept the input");
  expect(screen.getByLabelText("Comment")).toHaveValue("long");
  await userEvent.click(approve());
  await waitFor(() => expect(screen.getByText("revision 1, done")).toBeInTheDocument());
  expect(sent).toHaveLength(2);
});
