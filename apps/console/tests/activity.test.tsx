import { act, fireEvent } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { api } from "@/api/client";
import { usePolledQuery } from "@/hooks/use-polled-query";

import { renderWithClient } from "./helpers";
import { mockApi } from "./server-stub";

const server = mockApi();
let sent: (string | null)[] = []; // the header of every request
let answer: () => Response = () => HttpResponse.json({});

const read = () => api("GET", "/v1/tickets").catch(() => undefined);
const pass = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

function Queue() {
  usePolledQuery("/v1/tickets");
  return null;
}

beforeEach(async () => {
  answer = () => HttpResponse.json({});
  server.use(
    http.get("/v1/tickets", ({ request }) => {
      sent.push(request.headers.get("x-harborline-active"));
      return answer();
    }),
  );
  await read(); // takes an input that an earlier test left
  sent = [];
});
afterEach(() => vi.useRealTimers());

test.each(["pointerDown", "keyDown", "wheel"] as const)(
  "%s: the next request says so, and only that one",
  async (type) => {
    fireEvent[type](document.body);
    await read();
    await read();
    expect(sent).toEqual(["1", null]);
  },
);

test("moving the pointer, scrolling and focus are no input", async () => {
  fireEvent.pointerMove(document.body);
  fireEvent.scroll(window);
  fireEvent.focus(window);
  await read();
  expect(sent).toEqual([null]);
});

test("a forgotten tab: 31 minutes of polling without the header", async () => {
  vi.useFakeTimers();
  renderWithClient(<Queue />);
  await pass(31 * 60_000);
  expect(sent.length).toBeGreaterThan(300);
  expect(sent.filter((header) => header !== null)).toEqual([]);
  fireEvent.keyDown(document.body);
  await pass(20_000);
  expect(sent.filter((header) => header !== null)).toEqual(["1"]);
});

test.each([
  ["no answer", () => HttpResponse.error()],
  ["a server error", () => new HttpResponse("Internal Server Error", { status: 500 })],
])("%s does not lose the signal", async (_name, failure) => {
  answer = failure;
  fireEvent.keyDown(document.body);
  await read();
  answer = () => HttpResponse.json({});
  await read();
  await read();
  expect(sent).toEqual(["1", "1", null]);
});

test("a refusal was read by the API, so it took the signal", async () => {
  answer = () => HttpResponse.json({ error: "not_found" }, { status: 404 });
  fireEvent.keyDown(document.body);
  await read();
  await read();
  expect(sent).toEqual(["1", null]);
});

test("polling that keeps failing does not repeat one input for ever", async () => {
  vi.useFakeTimers();
  answer = () => new HttpResponse("Internal Server Error", { status: 500 });
  fireEvent.keyDown(document.body);
  await read();
  await pass(4 * 60_000);
  await read();
  await pass(2 * 60_000);
  await read(); // the last one with the header: only then is the input known to be old
  await read();
  expect(sent).toEqual(["1", "1", "1", null]);
});
