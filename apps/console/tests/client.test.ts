import { http, HttpResponse } from "msw";
import { expect, test, vi } from "vitest";

import { api, ApiError, type ApiPath, onUnauthenticated } from "@/api/client";

import { mockApi } from "./server-stub";

const server = mockApi();

test("sends JSON, the custom header and nothing else of note", async () => {
  let request: Request | undefined;
  server.use(
    http.post("/v1/auth/login", async (info) => {
      request = info.request.clone();
      return HttpResponse.json({ name: "Sam" });
    }),
  );

  await expect(api("POST", "/v1/auth/login", { body: { access_token: "t" } })).resolves.toEqual({
    name: "Sam",
  });
  expect(await request?.json()).toEqual({ access_token: "t" });
  expect(request?.headers.get("content-type")).toBe("application/json");
  expect(request?.headers.get("x-harborline-console")).toBe("1");
  expect(request?.headers.has("authorization")).toBe(false);
});

test("an empty 204 answer is undefined", async () => {
  server.use(http.post("/v1/auth/logout", () => new HttpResponse(null, { status: 204 })));
  await expect(api("POST", "/v1/auth/logout")).resolves.toBeUndefined();
});

test("a refusal becomes an ApiError with status, code and details", async () => {
  server.use(
    http.get("/v1/approvals/a", () =>
      HttpResponse.json({ error: "stale_revision", revision: 3 }, { status: 409 }),
    ),
  );
  const error = await api("GET", "/v1/approvals/a").catch((e: unknown) => e);
  expect(error).toBeInstanceOf(ApiError);
  expect(error).toMatchObject({ status: 409, code: "stale_revision", details: { revision: 3 } });
});

test.each([
  ["plain text", () => new HttpResponse("Internal Server Error", { status: 500 }), 500],
  ["a code that is a sentence", () => HttpResponse.json({ error: "No <b>" }, { status: 400 }), 400],
  ["JSON null", () => HttpResponse.json(null, { status: 502 }), 502],
])("an answer that is not the API's error body: %s", async (_name, answer, status) => {
  server.use(http.get("/v1/tickets", answer));
  await expect(api("GET", "/v1/tickets")).rejects.toMatchObject({
    status,
    code: "unexpected_answer",
  });
});

test("a success that is no JSON, and no answer at all", async () => {
  server.use(http.get("/v1/tickets", () => new HttpResponse("<html>")));
  await expect(api("GET", "/v1/tickets")).rejects.toMatchObject({ code: "unreadable_answer" });
  server.use(http.get("/v1/tickets", () => HttpResponse.error()));
  await expect(api("GET", "/v1/tickets")).rejects.toMatchObject({ status: 0, code: "no_answer" });
});

test("a 401 is announced, except the one of a sign-in attempt", async () => {
  const listener = vi.fn();
  const stop = onUnauthenticated(listener);
  const refuse = () => HttpResponse.json({ error: "unauthenticated" }, { status: 401 });
  server.use(http.post("/v1/auth/login", refuse), http.get("/v1/tickets", refuse));

  await expect(api("POST", "/v1/auth/login", { body: {} })).rejects.toMatchObject({ status: 401 });
  expect(listener).not.toHaveBeenCalled();
  await expect(api("GET", "/v1/tickets")).rejects.toMatchObject({ status: 401 });
  expect(listener).toHaveBeenCalledTimes(1);
  stop();
  await expect(api("GET", "/v1/tickets")).rejects.toMatchObject({ status: 401 });
  expect(listener).toHaveBeenCalledTimes(1);
});

test.each(["/v1/tickets/../auth/logout", "/v1/tickets/%2e%2e/x", "/v1/tickets/a b"])(
  "a path the browser would rewrite is not sent: %s",
  async (path) => {
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    await expect(api("GET", path as ApiPath)).rejects.toMatchObject({ code: "invalid_path" });
    expect(fetchSpy).not.toHaveBeenCalled();
    fetchSpy.mockRestore();
  },
);
