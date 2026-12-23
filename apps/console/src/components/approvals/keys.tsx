import type { ApprovalDecisionRow, ApprovalDetail } from "@/api/types";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { UntrustedText } from "@/components/untrusted-text";
import { MoneyText, TimeText } from "@/components/values";
import { keysOf } from "@/lib/approval-keys";
import { codeWords } from "@/lib/format";

/** "Needs: finance, supervisor. Given: finance by Fei, <time>. Missing: supervisor." */
export function Keys({ approval }: { approval: ApprovalDetail }) {
  const { given, lapsed } = keysOf(approval);
  return (
    <div className="grid gap-1">
      <p>Needs: {approval.approvers_required.join(", ")}.</p>
      <p>
        Given: {given.length === 0 && "none"}
        {given.map(({ role, row }, index) => (
          <span key={role}>
            {index > 0 && "; "}
            {role}
            {row && (
              <>
                {" by "}
                <UntrustedText text={row.user_name} />, <TimeText value={row.at} />
              </>
            )}
          </span>
        ))}
        .
      </p>
      <p>Missing: {approval.keys_missing.join(", ") || "none"}.</p>
      {lapsed.map(({ role, row }) => (
        <p key={role} className="text-sm">
          The {role} key of <UntrustedText text={row?.user_name ?? ""} /> no longer counts.
        </p>
      ))}
    </div>
  );
}

const DECISIONS: Readonly<Record<ApprovalDecisionRow["decision"], string>> = {
  approve: "Approved",
  edit: "Changed the amount and approved",
  reject: "Rejected",
  takeover: "Took the ticket over",
};

export function Decisions({ approval }: { approval: ApprovalDetail }) {
  if (approval.decisions.length === 0) {
    return <p className="text-sm">Nobody has decided anything yet.</p>;
  }
  return (
    <Table>
      <TableHeader>
        <TableRow>
          {["Who", "Decision", "Key", "Revision", "Comment", "When"].map((name) => (
            <TableHead key={name} scope="col">
              {name}
            </TableHead>
          ))}
        </TableRow>
      </TableHeader>
      <TableBody>
        {approval.decisions.map((row) => (
          <TableRow key={row.id}>
            <TableCell className="whitespace-normal">
              <UntrustedText text={row.user_name} />
            </TableCell>
            <TableCell className="whitespace-normal">
              {DECISIONS[row.decision]}
              {row.edited_action && (
                <>
                  {": "}
                  <EditedAction approval={approval} index={row.edited_action.action_index} />
                  <MoneyText value={row.edited_action.amount} />
                </>
              )}
            </TableCell>
            <TableCell>{row.role_key ?? "none"}</TableCell>
            <TableCell>
              {row.revision}
              {row.revision !== approval.revision && " (earlier)"}
            </TableCell>
            <TableCell className="whitespace-normal">
              <UntrustedText block text={row.comment} />
            </TableCell>
            <TableCell>
              <TimeText value={row.at} />
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

/** Names the action only when the request has more than one. */
function EditedAction({ approval, index }: { approval: ApprovalDetail; index: number }) {
  const action = approval.actions[index];
  if (approval.actions.length < 2 || action === undefined) return null;
  return `${codeWords(action.action_type)} (action ${index + 1}), `;
}
