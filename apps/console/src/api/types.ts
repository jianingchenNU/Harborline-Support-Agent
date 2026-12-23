/**
 * Hand-written until specs/001-support-agent/contracts/openapi-console.json exists (M7.B2).
 * Then this file only re-exports the generated types (`npm run generate:types`, output in
 * src/api/generated/). Screens import API types from here, never from the generated files.
 */

export type Role = "specialist" | "supervisor" | "finance" | "compliance" | "admin";

/** Body of POST /v1/auth/login. */
export interface LoginRequest {
  access_token: string;
}

/** Answer of POST /v1/auth/login and GET /v1/auth/me. */
export interface SignedInUser {
  user_id: string;
  name: string;
  roles: Role[];
}

/** `{"error": "<code>", ...details}` of every refused request. */
export interface ErrorBody {
  error: string;
  [detail: string]: unknown;
}

export interface Money {
  amount_minor: number;
  currency: string;
}
