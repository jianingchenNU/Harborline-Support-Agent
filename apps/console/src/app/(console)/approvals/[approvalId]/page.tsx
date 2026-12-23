import type { Metadata } from "next";

import { ApprovalView } from "@/components/approvals/approval-view";

export const metadata: Metadata = { title: "Approval | Harborline Support Agent" };

export default function ApprovalPage() {
  return <ApprovalView />;
}
