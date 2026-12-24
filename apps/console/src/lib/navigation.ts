import type { Role } from "@/api/types";

export interface Area {
  href: string;
  name: string;
  about: string;
  roles: Role[];
  /** Only in live mode (`make demo-live`). */
  live?: true;
}

/** The areas of the console and who sees them; the API decides who may read them. */
export const AREAS: readonly Area[] = [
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
  {
    href: "/write-as-buyer",
    name: "Write as a buyer",
    about: "Send the service a mail as one of the demo buyers",
    roles: ["specialist", "supervisor", "finance", "compliance", "admin"],
    live: true,
  },
];
