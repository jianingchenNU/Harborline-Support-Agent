import type { Metadata } from "next";

import { AuditTrail } from "@/components/tickets/audit-trail";

export const metadata: Metadata = { title: "Audit trail | Harborline Support Agent" };

export default function AuditPage() {
  return <AuditTrail />;
}
