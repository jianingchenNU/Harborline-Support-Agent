import type { ApprovalAction, ApprovalDetail, Verdict } from "@/api/types";
import { FactList } from "@/components/approvals/fact-value";
import { Facts } from "@/components/section";
import { UntrustedText } from "@/components/untrusted-text";
import { MoneyText } from "@/components/values";
import { codeWords, plainWords } from "@/lib/format";

/** One line per action: what a decision is about. Used on the page and in every confirmation. */
export function ActionLine({ action }: { action: ApprovalAction }) {
  const { amount } = action.payload;
  return (
    <>
      <strong>{codeWords(action.action_type)}</strong>
      {action.so_no !== null && (
        <>
          {" for "}
          <UntrustedText text={action.so_no} />
        </>
      )}
      {amount && (
        <>
          {": "}
          <strong>
            <MoneyText value={amount} />
          </strong>
        </>
      )}
    </>
  );
}

/** Each action as it is now, with what was proposed and the policy verdict on it. */
export function ActionList({ approval }: { approval: ApprovalDetail }) {
  return (
    <ol className="grid gap-3">
      {approval.actions.map((action, index) => {
        const verdict = approval.verdicts[index] ?? null;
        const proposed = approval.proposed_actions[index]?.payload.amount;
        const { amount, ...others } = action.payload;
        const edited =
          amount &&
          proposed &&
          (amount.amount_minor !== proposed.amount_minor || amount.currency !== proposed.currency);
        return (
          <li key={index} className="grid gap-3 rounded-lg border p-4">
            <p>
              <ActionLine action={action} />
            </p>
            {edited && (
              <p className="text-sm">
                An approver changed the amount. The agent proposed <MoneyText value={proposed} />.
              </p>
            )}
            <Facts
              items={[
                ["Risk tier", action.tier],
                ["Why", action.rationale && <UntrustedText text={action.rationale} />],
                ["Follow-up", action.follow_up && "An action that moves money follows."],
              ]}
            />
            <FactList values={others} />
            {verdict ? (
              <VerdictText verdict={verdict} edited={Boolean(edited)} />
            ) : (
              <p className="text-sm">No policy covers this action, so there is no verdict.</p>
            )}
          </li>
        );
      })}
    </ol>
  );
}

function VerdictText({ verdict, edited }: { verdict: Verdict; edited: boolean }) {
  return (
    <div role="group" aria-label="Policy verdict" className="grid gap-2 border-t pt-3">
      <h3 className="font-medium">Policy verdict: {codeWords(verdict.decision)}</h3>
      {edited && (
        <p className="text-sm">This verdict is on the proposed amount, not on the changed one.</p>
      )}
      <Facts
        items={[
          ["Rules", <TextList key="rules" items={verdict.rule_ids} />],
          ["Reasons", <TextList key="reasons" items={verdict.reasons} />],
          ["Approvers", verdict.approvers.join(", ")],
          ["Resolution", verdict.resolution && codeWords(verdict.resolution)],
          ["Ask for", verdict.ask_for.length > 0 && <TextList items={verdict.ask_for} />],
          [
            "Policy",
            <UntrustedText
              key="p"
              text={`${codeWords(verdict.policy_id)}, ${verdict.policy_version}`}
            />,
          ],
        ].map(([name, value]) => [name as string, value || null] as const)}
      />
      <h4 className="text-sm font-medium">Computed facts</h4>
      <FactList values={verdict.computed} />
    </div>
  );
}

function TextList({ items }: { items: readonly string[] }) {
  if (items.length === 0) return "none";
  return (
    <ul>
      {items.map((item, index) => (
        <li key={index}>
          <UntrustedText text={plainWords(item)} />
        </li>
      ))}
    </ul>
  );
}
