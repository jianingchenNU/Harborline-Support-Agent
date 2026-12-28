import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";

import { ApiError } from "@/api/client";
import { EmptyState, ErrorState } from "@/components/states";
import { FlagLabels, StatusLabel } from "@/components/status-label";
import { TimeText } from "@/components/values";
import { formatAge, formatMoney, formatSize, formatTime, plainWords } from "@/lib/format";
import { labelOf } from "@/lib/labels";
import { reasonText } from "@/lib/reasons";

test.each([
  [46944, "GBP", "GBP 469.44"],
  [123456789, "USD", "USD 1,234,567.89"],
  [5, "EUR", "EUR 0.05"],
  [0, "EUR", "EUR 0.00"],
  [-1050, "EUR", "EUR -10.50"],
  [1500, "JPY", "JPY 1,500"],
  [1500, "KWD", "KWD 1.500"],
  [9007199254740991, "USD", "USD 90,071,992,547,409.91"],
  [1500, "XYZ", "1,500 minor units of XYZ"],
  [1500, "constructor", "1,500 minor units of constructor"],
  [1.5, "USD", "Amount not readable"],
  [2 ** 53, "USD", "Amount not readable"],
])("%d %s is shown as %s", (amount_minor, currency, expected) => {
  expect(formatMoney({ amount_minor, currency })).toBe(expected);
});

test.each([
  ["2026-12-08T10:42:00+00:00", "08 Dec 2026, 10:42 UTC"],
  ["2026-12-08T10:42:00.123456Z", "08 Dec 2026, 10:42 UTC"],
  ["2026-12-08T00:30:00+01:00", "07 Dec 2026, 23:30 UTC"],
  ["2026-12-08T10:42:00", "Time not readable"],
  ["soon", "Time not readable"],
])("the time %s is shown as %s", (iso, expected) => {
  expect(formatTime(iso)).toBe(expected);
});

test("a time keeps its exact value for machines", () => {
  render(<TimeText value="2026-12-08T10:42:00Z" />);
  expect(screen.getByText("08 Dec 2026, 10:42 UTC")).toHaveAttribute(
    "datetime",
    "2026-12-08T10:42:00Z",
  );
});

test("a status is words and a sign, not colour alone", () => {
  const { container } = render(<StatusLabel kind="ticket" value="human_review" />);
  expect(container).toHaveTextContent("…Human review");
});

test("an unknown value is shown as the words of its code", () => {
  expect(labelOf("flag", "new_flag")).toEqual({ text: "New flag", tone: "neutral" });
  expect(labelOf("flag", "toString")).toEqual({ text: "ToString", tone: "neutral" });
});

test("all flags are listed; without flags there is no list", () => {
  const { rerender } = render(<FlagLabels flags={["bec_suspected", "unverified_sender"]} />);
  expect(screen.getAllByRole("listitem").map((item) => item.textContent)).toEqual([
    "✕Suspected payment fraud",
    "!Unverified sender",
  ]);
  rerender(<FlagLabels flags={[]} />);
  expect(screen.queryByRole("list")).not.toBeInTheDocument();
});

test("empty and error states", () => {
  render(
    <>
      <EmptyState>No tickets in this queue</EmptyState>
      <ErrorState error={new ApiError(409, "not_releasable", { reason: "guard_failed" })} />
      <ErrorState error={new ApiError(418, "teapot")} />
      <ErrorState error={new Error("secret detail")} />
    </>,
  );
  expect(screen.getByText("No tickets in this queue")).toBeInTheDocument();
  expect(
    screen.getByText("This reply cannot be released. The text failed the output checks."),
  ).toBeInTheDocument();
  expect(screen.getByText("The service refused the request (Teapot).")).toBeInTheDocument();
  expect(screen.queryByText(/secret detail/)).not.toBeInTheDocument();
});

test.each([
  ["2026-12-08T10:00:30Z", "less than a minute"],
  ["2026-12-08T09:59:00Z", "2 minutes"],
  ["2026-12-08T09:00:00Z", "1 hour"],
  ["2026-12-05T10:01:00Z", "3 days"],
  ["2026-12-08T11:00:00Z", null],
  ["soon", null],
])("the age of %s", (iso, expected) => {
  expect(formatAge(iso, Date.parse("2026-12-08T10:01:00Z"))).toBe(expected);
});

test("file sizes", () => {
  expect([1, 999, 20_480, 2_500_000].map(formatSize)).toEqual([
    "1 byte",
    "999 bytes",
    "20 kB",
    "2.5 MB",
  ]);
});

test("codes become words, what a person wrote stays", () => {
  expect(reasonText("sanctions_hit")).toBe("Sanctions match");
  expect(reasonText("a_new_reason")).toBe("A new reason");
  expect(plainWords("claim_window:open")).toBe("Claim window: open");
  for (const text of ["po_1011", "Ref AB:12", "cups broken"]) expect(plainWords(text)).toBe(text);
});
