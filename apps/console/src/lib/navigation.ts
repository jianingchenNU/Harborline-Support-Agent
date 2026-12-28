import type { Role } from "@/api/types";

export interface Area {
  href: string;
  name: string;
  roles: Role[];
  /** Only in live mode (`make demo-live`). */
  live?: true;
}

/** The areas of the console and who sees them; the API decides who may read them. */
export const AREAS: readonly Area[] = [
  {
    href: "/tickets",
    name: "Tickets",
    roles: ["specialist", "supervisor", "finance", "compliance", "admin"],
  },
  {
    href: "/approvals",
    name: "Approvals",
    roles: ["supervisor", "finance", "compliance"],
  },
  {
    href: "/write-as-buyer",
    name: "Write as a buyer",
    roles: ["specialist", "supervisor", "finance", "compliance", "admin"],
    live: true,
  },
];
