/**
 * API types for the screens: the types generated from the contract
 * (specs/001-support-agent/contracts/openapi-console.json, `npm run generate:types`) and a few
 * names for parts of them. Screens import from here, never from src/api/generated.
 */
import type { ErrorBody, SessionUser, TicketEventItem, TicketsListData } from "@/api/generated";

export type * from "@/api/generated";

export type SignedInUser = SessionUser;
export type Role = SessionUser["roles"][number];
export type ErrorCode = ErrorBody["error"];
export type TicketQueue = NonNullable<NonNullable<TicketsListData["query"]>["queue"]>;
export type EventActor = TicketEventItem["actor"];
