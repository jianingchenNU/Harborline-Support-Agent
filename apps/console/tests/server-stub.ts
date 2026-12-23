import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll } from "vitest";

/** A mocked API for one test file. A request without a handler is an error. */
export function mockApi(...handlers: Parameters<typeof setupServer>) {
  const server = setupServer(...handlers);
  beforeAll(() => server.listen({ onUnhandledFrame: "error" }));
  afterEach(() => server.resetHandlers());
  afterAll(() => server.close());
  return server;
}
