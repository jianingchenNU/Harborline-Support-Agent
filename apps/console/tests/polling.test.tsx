import { act, screen } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { usePolledQuery } from "@/hooks/use-polled-query";

import { renderWithClient } from "./helpers";
import { mockApi } from "./server-stub";

const server = mockApi();
let reads = 0;
let visibility: DocumentVisibilityState = "visible";

function Queue() {
  const { data, error } = usePolledQuery<{ n: number }>("/v1/tickets");
  return <p>{`${data ? `read ${data.n}` : "nothing"}${error ? ` ${error.code}` : ""}`}</p>;
}

const pass = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

beforeEach(() => {
  reads = 0;
  visibility = "visible";
  vi.spyOn(document, "visibilityState", "get").mockImplementation(() => visibility);
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
  server.use(http.get("/v1/tickets", () => HttpResponse.json({ n: ++reads })));
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

test("reads every 5 seconds while the tab is visible, and not while it is hidden", async () => {
  renderWithClient(<Queue />);
  await vi.waitFor(() => expect(screen.getByText("read 1")).toBeInTheDocument());
  await pass(4_000); // waitFor itself moves the clock a little
  expect(reads).toBe(1);
  await pass(1_100);
  await vi.waitFor(() => expect(screen.getByText("read 2")).toBeInTheDocument());

  visibility = "hidden";
  await pass(30_000);
  expect(reads).toBe(2);

  visibility = "visible";
  await pass(5_100);
  await vi.waitFor(() => expect(reads).toBe(3));
});

test("a refusal ends the polling and keeps the last data", async () => {
  renderWithClient(<Queue />);
  await vi.waitFor(() => expect(screen.getByText("read 1")).toBeInTheDocument());
  let refused = 0;
  server.use(
    http.get("/v1/tickets", () => {
      refused += 1;
      return HttpResponse.json({ error: "role_not_permitted" }, { status: 403 });
    }),
  );
  await pass(5_100);
  await vi.waitFor(() => expect(screen.getByText("read 1 role_not_permitted")).toBeInTheDocument());
  await pass(30_000);
  expect(refused).toBe(1);
});
