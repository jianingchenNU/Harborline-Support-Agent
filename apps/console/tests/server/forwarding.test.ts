import { type ChildProcess, spawn } from "node:child_process";
import { cpSync, globSync } from "node:fs";
import {
  createServer,
  type IncomingHttpHeaders,
  type IncomingMessage,
  request,
  type Server,
} from "node:http";
import { afterAll, beforeAll, beforeEach, expect, test } from "vitest";

const API_PORT = 4010; // the address `npm run test:server` builds in
const PORT = 4011;
const COOKIE =
  "__Host-hl_session=stub-session; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age=28800";
const OTHER_COOKIE = "second=1; Path=/; Expires=Wed, 23 Dec 2026 10:00:00 GMT";

interface Seen {
  method: string;
  url: string;
  headers: IncomingHttpHeaders;
  rawHeaders: string[];
  body: string;
}
let seen: Seen[] = [];
let stub: Server;
let server: ChildProcess;
let output = "";

async function read(message: IncomingMessage): Promise<string> {
  const chunks: Buffer[] = [];
  for await (const chunk of message) chunks.push(chunk as Buffer);
  return Buffer.concat(chunks).toString();
}

/** node:http, because fetch drops or rewrites the headers and paths this test is about. */
async function send(
  path: string,
  { method = "GET", headers = {}, body }: { method?: string; headers?: object; body?: string } = {},
) {
  const { promise, resolve, reject } = Promise.withResolvers<IncomingMessage>();
  request({ host: "127.0.0.1", port: PORT, path, method, headers: { ...headers } }, resolve)
    .on("error", reject)
    .end(body);
  const answer = await promise;
  return { status: answer.statusCode, headers: answer.headers, body: await read(answer) };
}

beforeAll(async () => {
  stub = createServer((message, answer) => {
    void read(message).then((body) => {
      const { method = "", url = "", headers, rawHeaders } = message;
      seen.push({ method, url, headers, rawHeaders, body });
      const status = url === "/v1/auth/me" ? 401 : 200;
      answer.writeHead(
        status,
        [
          ["Content-Type", "application/json"],
          ["Set-Cookie", COOKIE],
          ["Set-Cookie", OTHER_COOKIE],
        ].flat(),
      );
      answer.end(JSON.stringify({ stub: true }));
    });
  });
  await new Promise<void>((resolve) => stub.listen(API_PORT, "127.0.0.1", resolve));

  // As in the Dockerfile: the standalone output with the static files beside it.
  cpSync(".next/static", ".next/standalone/.next/static", { recursive: true });
  server = spawn("node", [".next/standalone/server.js"], {
    env: {
      ...process.env,
      NODE_ENV: "production",
      HOSTNAME: "127.0.0.1",
      PORT: String(PORT),
      // Set at run time it must change nothing: the address is in the build.
      CONSOLE_API_ORIGIN: "http://127.0.0.1:1",
    },
  });
  const { promise, resolve, reject } = Promise.withResolvers<void>();
  const collect = (chunk: Buffer) => {
    output += chunk.toString();
    if (output.includes("Ready")) resolve();
  };
  server.stdout?.on("data", collect);
  server.stderr?.on("data", collect);
  server.on("exit", () => reject(new Error(`the console server ended:\n${output}`)));
  await promise;
}, 60_000);

afterAll(() => {
  server.removeAllListeners("exit");
  server.kill();
  stub.close();
});

beforeEach(() => {
  seen = [];
});

test("a sign-in passes both ways unchanged", async () => {
  const body = JSON.stringify({ access_token: "stub-token" });
  const answer = await send("/v1/auth/login", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "Content-Length": Buffer.byteLength(body),
      Cookie: "__Host-hl_session=old",
      Origin: "http://localhost:3000",
      "Sec-Fetch-Site": "same-origin",
      "X-Harborline-Console": "1",
    },
    body,
  });

  expect(answer.status).toBe(200);
  expect(answer.headers["set-cookie"]).toEqual([COOKIE, OTHER_COOKIE]);
  expect(answer.body).toBe('{"stub":true}');
  expect(seen).toHaveLength(1);
  expect(seen[0]).toMatchObject({ method: "POST", url: "/v1/auth/login", body });
  expect(seen[0]?.headers).toMatchObject({
    "content-type": "application/json",
    cookie: "__Host-hl_session=old",
    origin: "http://localhost:3000",
    "sec-fetch-site": "same-origin",
    "x-harborline-console": "1",
  });
});

test("another origin and a missing one reach the API as they are", async () => {
  const headers = { Origin: "http://localhost:8025", "Sec-Fetch-Site": "same-site" };
  await send("/v1/approvals/a1/decision", { method: "POST", headers });
  await send("/v1/approvals/a1/decision", { method: "POST" });

  expect(seen.map((s) => [s.headers.origin, s.headers["sec-fetch-site"]])).toEqual([
    ["http://localhost:8025", "same-site"],
    [undefined, undefined],
  ]);
});

test.each([
  "/v1/auth/me",
  "/v1/auth/logout",
  "/v1/tickets",
  "/v1/tickets?queue=review&cursor=a%2Bb",
  "/v1/tickets/8f14e45f-ceea-4670-a1a1-0123456789ab/events?cursor=12",
  "/v1/tickets/8f14e45f-ceea-4670-a1a1-0123456789ab/drafts/d_1/release",
  "/v1/tickets/8f14e45f-ceea-4670-a1a1-0123456789ab/attachments/8f14e45f-ceea-4670-a1a1-0123456789ab/image",
  "/v1/approvals?status=awaiting_approval&role=finance",
  "/v1/approvals/8f14e45f-ceea-4670-a1a1-0123456789ab",
])("forwarded: %s", async (path) => {
  const answer = await send(path);

  expect(seen.map((s) => s.url)).toEqual([path]);
  expect(answer.status).toBe(path === "/v1/auth/me" ? 401 : 200);
  // The answer is the API's own: the console adds none of its headers to it.
  expect(answer.headers).not.toHaveProperty("content-security-policy");
  expect(answer.headers).not.toHaveProperty("x-content-type-options");
});

test.each([
  "/v1/inbound/email/postmark",
  "/inbound/email/postmark",
  "/metrics",
  "/readyz",
  "/healthz",
  "/docs",
  "/openapi.json",
  "/v1",
  "/v1/",
  "/v1/authx/login",
  "/v1/ticketsx",
  "/v2/tickets",
  "/V1/../metrics",
  "/v1/tickets/../../metrics",
  "/v1/tickets/../inbound/email/postmark",
  "/v1/tickets/%2e%2e/%2e%2e/metrics",
  "/v1/tickets/%2e%2e/inbound/email/postmark",
  "/v1/tickets/..%2f..%2fmetrics",
  "/v1/tickets/%252e%252e/%252e%252e/metrics",
  "/v1/tickets/..;/..;/metrics",
  "/v1/tickets\\..\\..\\metrics",
  "/v1/auth//metrics",
  "//127.0.0.1:4010/metrics",
  "http://127.0.0.1:4010/metrics",
])("not forwarded: %s", async (path) => {
  for (const method of ["GET", "POST"]) {
    const answer = await send(path, { method });
    expect(answer.body).not.toContain("stub");
  }
  expect(seen).toEqual([]);
});

test.each(["/", "/sign-in", "/tickets", "/tickets/1/audit", "/unknown-page"])(
  "the page %s has the policy and its own nonce on every script and style",
  async (path) => {
    const [first, second] = [await send(path), await send(path)];

    const policies = [first, second].map((a) => a.headers["content-security-policy"] as string);
    const nonces = policies.map((policy) => /'nonce-([^']+)'/.exec(policy)?.[1] ?? "none");
    expect(nonces[0]).toMatch(/^[A-Za-z0-9+/]{24}$/);
    expect(nonces[0]).not.toBe(nonces[1]);
    expect(policies[0]?.split("; ")).toEqual([
      "default-src 'none'",
      `script-src 'self' 'nonce-${nonces[0]}' 'strict-dynamic'`,
      `style-src 'self' 'nonce-${nonces[0]}'`,
      "img-src 'self'",
      "font-src 'self'",
      "connect-src 'self'",
      "base-uri 'none'",
      "form-action 'none'",
      "frame-ancestors 'none'",
    ]);
    const scripts = first.body.match(/<script\b[^>]*>/g) ?? [];
    expect(scripts.length).toBeGreaterThan(0);
    for (const tag of scripts) expect(tag).toContain(`nonce="${nonces[0]}"`);
    expect(first.body).not.toMatch(/<style\b(?![^>]*nonce=)|\sstyle="/);
    expect(first.headers).toMatchObject({
      "x-content-type-options": "nosniff",
      "x-frame-options": "DENY",
      "referrer-policy": "same-origin",
      "cross-origin-opener-policy": "same-origin",
      "cross-origin-resource-policy": "same-origin",
    });
    expect(first.headers["cache-control"]).toContain("no-store");
    expect(first.headers).not.toHaveProperty("x-powered-by");
    expect(first.headers).not.toHaveProperty("set-cookie");
    expect(seen).toEqual([]); // no data is fetched on the server
  },
);

test("a client cannot switch the policy off", async () => {
  const headers = { purpose: "prefetch", "next-router-prefetch": "1", "x-middleware-next": "1" };
  const answer = await send("/sign-in", { headers });
  expect(answer.headers["content-security-policy"]).toContain("frame-ancestors 'none'");
});

test("nothing that was sent is in the server's output", () => {
  expect(output).not.toMatch(/stub-token|stub-session|hl_session/);
});

test("the console has no route handler", () => {
  expect(globSync("src/**/route.{ts,tsx,js}")).toEqual([]);
});
