import type { Metadata } from "next";

import { ApprovalQueue } from "@/components/approvals/approval-queue";

export const metadata: Metadata = { title: "Approvals | Harborline Support Agent" };

export default function ApprovalsPage() {
  return <ApprovalQueue />;
}
