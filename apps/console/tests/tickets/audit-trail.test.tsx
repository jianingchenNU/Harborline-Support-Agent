import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, test, vi } from "vitest";

import { AuditTrail } from "@/components/tickets/audit-trail";

import { mockApi } from "../server-stub";
import { DRAFT, event, lee, TICKET } from "./fixtures";
import { refuse, showAs } from "./page";

vi.mock("next/navigation", async () => (await import("./route")).navigation());

const server = mockApi();
const PATH = `/v1/tickets/${TICKET}/events`;
const items = () => screen.getAllByRole("listitem").map((item) => item.textContent ?? "");

test("events in the order of their ids, whatever their times say; then the next page", async () => {
  const cursors: (string | null)[] = [];
  server.use(
    http.get(PATH, ({ request }) => {
      const cursor = new URL(request.url).searchParams.get("cursor");
      cursors.push(cursor);
      return HttpResponse.json(
        cursor === null
          ? {
              items: [
                event(12, { at: "2026-12-01T00:00:00Z" }),
                event(3, { at: "2026-12-23T00:00:00Z" }),
              ],
              next_cursor: "a+b=",
            }
          : { items: [event(12), event(20)], next_cursor: null },
      );
    }),
  );
  showAs(lee, <AuditTrail />);
  await screen.findByRole("region", { name: "Audit trail" });
  expect(items().map((text) => /^\d+/.exec(text)?.[0])).toEqual(["3", "12"]);
  await userEvent.click(screen.getByRole("button", { name: "Load more" }));
  await vi.waitFor(() => expect(items()).toHaveLength(3));
  expect(cursors).toEqual([null, "a+b="]);
  expect(screen.queryByRole("button", { name: "Load more" })).not.toBeInTheDocument();
});

test("who did it, the payload as plain text, and unknown types as they are", async () => {
  server.use(
    http.get(PATH, () =>
      HttpResponse.json({
        items: [
          event(1, {
            type: "reply.released",
            actor: { type: "user", user_id: lee.user_id, name: "Lee" },
            payload: { draft_id: DRAFT, nested: { html: "<img src=x>\u202E" } },
            policy_version: "2026-12",
          }),
          event(2, { type: "future.event", actor: { type: "agent", user_id: null, name: null } }),
        ],
        next_cursor: null,
      }),
    ),
  );
  showAs(lee, <AuditTrail />);
  await screen.findByRole("region", { name: "Audit trail" });
  const [first, second] = items();
  expect(first).toContain("A person released the reply");
  expect(first).toContain("reply.released");
  expect(first).toContain("by Lee");
  expect(first).toContain(DRAFT);
  expect(first).toContain('"html": "<img src=x>hidden: U+202E"');
  expect(first).toContain("2026-12");
  expect(second).toContain("future.event");
  expect(second).toContain("by the agent");
  expect(document.querySelector("img")).toBeNull();
});

test("no events, and a refusal", async () => {
  server.use(http.get(PATH, () => HttpResponse.json({ items: [], next_cursor: null })));
  const { unmount } = showAs(lee, <AuditTrail />);
  expect(await screen.findByText("No events")).toBeInTheDocument();
  unmount();
  server.use(http.get(PATH, () => refuse(404, "not_found")));
  showAs(lee, <AuditTrail />);
  expect(await screen.findByRole("alert")).toHaveTextContent("This does not exist.");
});
