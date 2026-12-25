import { readFileSync } from "node:fs";
import { expect, test } from "vitest";

import { ApiError } from "@/api/client";
import { errorText } from "@/lib/error-text";

// The generated types carry the codes of each operation in the comments of its answers.
const types = readFileSync("src/api/generated/types.gen.ts", "utf8");

function codes(operation: string): string[] {
  const block = types.split(`export type ${operation}Errors = {`)[1]?.split("\n};")[0] ?? "";
  return [...block.matchAll(/`([a-z_]+)`/g)].map((match) => match[1] ?? "");
}

test.each([
  ["TicketsList", 2],
  ["TicketsDetail", 3],
  ["TicketsEvents", 3],
  ["TicketsTakeover", 5],
  ["DraftsRelease", 11],
  ["ReplyCheck", 8],
  ["ReplyTarget", 3],
  ["TicketsClose", 8],
  ["RepliesCreate", 12],
  ["DraftRequestsCreate", 11],
  ["DraftRequestsGet", 5],
  ["DraftsDiscard", 9],
])("every error code of %s has a text of its own", (operation, count) => {
  expect(codes(operation)).toHaveLength(count);
  const texts = codes(operation).map((code) => errorText(new ApiError(418, code)));
  expect(texts.filter((text) => text.startsWith("The service refused the request ("))).toEqual([]);
  expect(new Set(texts).size).toBe(count);
});
