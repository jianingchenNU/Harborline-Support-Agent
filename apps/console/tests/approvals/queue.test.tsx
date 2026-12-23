import { screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { expect, test, vi } from "vitest";

import type { ApprovalQueueItem } from "@/api/types";
import { ApprovalQueue } from "@/components/approvals/approval-queue";

import { mockApi } from "../server-stub";
import { APPROVAL, sam, TICKET } from "../tickets/fixtures";
import { refuse, showAs } from "../tickets/page";
import { queueItem } from "./fixtures";

vi.mock("next/navigation", async () => (await import("./route")).navigation());

const server = mockApi();
function show(items: ApprovalQueueItem[]) {
  server.use(http.get("/v1/approvals", () => HttpResponse.json({ items })));
  showAs(sam, <ApprovalQueue />);
}

test("lists ticket, tier, keys, due and flags in the order of the API", async () => {
  show([
    queueItem({ overdue: true, ticket_flags: ["example"] }),
    queueItem({
      id: TICKET,
      ticket_no: 1007,
      tier: "R2",
      approvers_required: ["finance", "supervisor"],
      keys_given: ["finance"],
    }),
  ]);
  const link = await screen.findByRole("link", { name: "HL-#1042" });
  expect(link).toHaveAttribute("href", `/approvals/${APPROVAL}`);
  const [, first, second] = screen.getAllByRole("row");
  expect(first).toHaveTextContent("HL-#1042R3nonesupervisor08 Dec 2026, 17:00 UTC");
  expect(within(first!).getByText("Overdue")).toBeInTheDocument();
  expect(within(first!).getByText("Example, no agent run")).toBeInTheDocument();
  expect(second).toHaveTextContent("HL-#1007R2financesupervisor08 Dec 2026, 17:00 UTC");
  expect(within(second!).queryByText("Overdue")).not.toBeInTheDocument(); // not from this clock
});

test("an empty queue says so", async () => {
  show([]);
  expect(await screen.findByText("Nothing is waiting for a decision")).toBeInTheDocument();
});

test("a full answer says that it may not be everything", async () => {
  show(Array.from({ length: 500 }, () => queueItem()).map((item, n) => ({ ...item, id: `${n}` })));
  expect(await screen.findByText(/Only the 500 requests/)).toBeInTheDocument();
});

test("a refused read is explained and is not an empty queue", async () => {
  server.use(http.get("/v1/approvals", () => refuse(403, "role_not_permitted")));
  showAs(sam, <ApprovalQueue />);
  expect(await screen.findByRole("alert")).toHaveTextContent("Your role does not permit this.");
  expect(screen.queryByText("Nothing is waiting for a decision")).not.toBeInTheDocument();
});
