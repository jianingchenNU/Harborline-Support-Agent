import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll } from "vitest";

const noPublicDemo = http.get("/v1/auth/demo", () =>
  HttpResponse.json({ on: false, people: [], next_reset_at: null }),
);

/** A mocked API for one test file, outside the public demo. A request without a handler is an error. */
export function mockApi(...handlers: Parameters<typeof setupServer>) {
  const server = setupServer(...handlers, noPublicDemo);
  beforeAll(() => server.listen({ onUnhandledFrame: "error" }));
  afterEach(() => server.resetHandlers());
  afterAll(() => server.close());
  return server;
}
