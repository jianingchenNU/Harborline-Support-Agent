import type { ErrorBody } from "@/api/types";

/** The areas the console server forwards; see next.config.ts. */
export type ApiPath = `/v1/${"auth" | "tickets" | "approvals"}${string}`;

/** Another origin cannot send this header without a preflight, which the API never allows. */
export const CONSOLE_HEADER = "X-Harborline-Console";

/** Every failed request. `status` 0: no answer arrived, so the outcome is unknown. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    readonly details: Readonly<Record<string, unknown>> = {},
  ) {
    super(`${status} ${code}`);
    this.name = "ApiError";
  }
}

const unauthenticated = new Set<() => void>();

/** Called on every 401 except the one of a sign-in attempt. Returns the unsubscribe function. */
export function onUnauthenticated(listener: () => void): () => void {
  unauthenticated.add(listener);
  return () => unauthenticated.delete(listener);
}

/**
 * One request to the API, never repeated here. Ids go into `path` through encodeURIComponent; a
 * path that the browser would rewrite ("..", spaces) is refused before anything is sent.
 */
export async function api<T>(
  method: "GET" | "POST",
  path: ApiPath,
  { body, signal }: { body?: unknown; signal?: AbortSignal } = {},
): Promise<T> {
  const url = new URL(path, window.location.origin);
  if (url.origin !== window.location.origin || url.pathname + url.search !== path) {
    throw new ApiError(400, "invalid_path");
  }
  const headers: Record<string, string> = { Accept: "application/json", [CONSOLE_HEADER]: "1" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let response: Response;
  let text: string;
  try {
    response = await fetch(url, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal,
      credentials: "same-origin",
      cache: "no-store",
      redirect: "error",
    });
    text = await response.text();
  } catch (error) {
    if (signal?.aborted) throw error;
    throw new ApiError(0, "no_answer");
  }
  if (response.ok) return parse(text, response.status) as T;
  if (response.status === 401 && path !== "/v1/auth/login") {
    unauthenticated.forEach((listener) => listener());
  }
  throw refusal(response.status, text);
}

function parse(text: string, status: number): unknown {
  if (text === "") return undefined;
  try {
    return JSON.parse(text);
  } catch {
    throw new ApiError(status, "unreadable_answer");
  }
}

function refusal(status: number, text: string): ApiError {
  try {
    const { error, ...details } = JSON.parse(text) as ErrorBody;
    if (/^[a-z0-9_]{1,64}$/.test(error)) return new ApiError(status, error, details);
  } catch {
    // Not the API's error body, for example the console server's plain 500.
  }
  return new ApiError(status, "unexpected_answer");
}
