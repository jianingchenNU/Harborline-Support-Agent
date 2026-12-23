import type { Role } from "@/api/types";

/** The areas of the console and who sees them; the API decides who may read them. */
export const AREAS: readonly { href: string; name: string; about: string; roles: Role[] }[] = [
  {
    href: "/tickets",
    name: "Tickets",
    about: "Queues, threads, held replies and the audit trail",
    roles: ["specialist", "supervisor", "finance", "compliance", "admin"],
  },
  {
    href: "/approvals",
    name: "Approvals",
    about: "Actions that wait for a decision",
    roles: ["supervisor", "finance", "compliance"],
  },
];
