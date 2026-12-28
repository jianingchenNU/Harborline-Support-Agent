"use client";

import Link from "next/link";

import { hasRole, useUser } from "@/api/session";
import type { CaseFile, CaseFiles, ExecutedAction, TicketApproval } from "@/api/types";
import { Facts } from "@/components/section";
import { EmptyState } from "@/components/states";
import { StatusLabel } from "@/components/status-label";
import { UntrustedText } from "@/components/untrusted-text";
import { TimeText } from "@/components/values";
import { codeWords, count, formatMoney } from "@/lib/format";
import { labelOf } from "@/lib/labels";
import { AREAS } from "@/lib/navigation";
import { reasonText } from "@/lib/reasons";

const APPROVAL_ROLES = AREAS.find(({ href }) => href === "/approvals")?.roles ?? [];

export function Approvals({ items }: { items: readonly TicketApproval[] }) {
  const mayOpen = hasRole(useUser(), APPROVAL_ROLES);
  if (items.length === 0) return <EmptyState>No approval requests</EmptyState>;
  return (
    <ul className="grid gap-3">
      {items.map((item) => {
        const actions = item.action_types.map(codeWords).join(", ");
        return (
          <li key={item.id} className="grid gap-2 rounded-lg border p-4">
            <p className="flex flex-wrap items-center gap-2 text-sm">
              <strong>
                {mayOpen ? (
                  <Link
                    href={`/approvals/${encodeURIComponent(item.id)}`}
                    className="underline underline-offset-4"
                  >
                    {actions}
                  </Link>
                ) : (
                  actions
                )}
              </strong>
              <StatusLabel kind="approval" value={item.status} />
              {item.overdue && <StatusLabel kind="flag" value="overdue" />}
            </p>
            <Facts
              items={[
                ["Risk tier", item.tier],
                ["Needs", item.approvers_required.join(", ")],
                ["Given", item.keys_given.join(", ") || "none"],
                ["Missing", item.keys_missing.join(", ") || "none"],
                ["Requested", <TimeText key="requested" value={item.requested_at} />],
                ["Due", <TimeText key="due" value={item.due_at} />],
                ["Decided", item.decided_at && <TimeText value={item.decided_at} />],
                ["Ended because", item.closure_reason && codeWords(item.closure_reason)],
              ]}
            />
          </li>
        );
      })}
    </ul>
  );
}

/** "NotFound" → "Not found", "version_changed" → "Version changed". */
const errorWords = (code: string): string =>
  codeWords(
    code.replace(/([a-z])([A-Z])/g, (_, a: string, b: string) => `${a} ${b.toLowerCase()}`),
  );

export function ExecutedActions({ items }: { items: readonly ExecutedAction[] }) {
  if (items.length === 0) return <EmptyState>No action was carried out</EmptyState>;
  return (
    <ul className="grid gap-3">
      {items.map((item) => (
        <li key={item.event_id} className="grid gap-2 rounded-lg border p-4">
          <p className="flex flex-wrap items-center gap-2 text-sm">
            <strong>{codeWords(item.action_type)}</strong>
            {item.outcome === "ok" ? (
              <StatusLabel kind="outcome" value="ok" />
            ) : (
              <span>
                Not done: <UntrustedText text={codeWords(item.outcome)} />
              </span>
            )}
            <TimeText value={item.at} />
          </p>
          <Facts
            items={[
              ["Record", item.entity_id && <UntrustedText text={item.entity_id} />],
              [
                "Error",
                (item.error_type ?? item.code) && (
                  <UntrustedText
                    text={[item.error_type, item.code]
                      .filter((part) => part !== null)
                      .map(errorWords)
                      .join(", ")}
                  />
                ),
              ],
              ...Object.entries(item.result_ids).map(
                ([name, value]) =>
                  [codeWords(name), <UntrustedText key={name} text={String(value)} />] as const,
              ),
              ["Approval", item.approval_id === null ? "Not needed" : "Given"],
            ]}
          />
        </li>
      ))}
    </ul>
  );
}

/** The API sends the content to supervisor, compliance and admin; the others see the number. */
export function CaseFileBlock({ files }: { files: CaseFiles }) {
  if (files.count === 0) return <EmptyState>No escalation case file</EmptyState>;
  if (files.items === null) {
    return (
      <p className="text-sm">
        This ticket has {count(files.count, "case file")}. Only a supervisor, compliance or an admin
        can read {files.count === 1 ? "it" : "them"}.
      </p>
    );
  }
  return (
    <ul className="grid gap-3">
      {files.items.map((file) => (
        <li key={file.id} className="rounded-lg border p-4">
          <CaseFileText file={file} />
        </li>
      ))}
    </ul>
  );
}

function CaseFileText({ file }: { file: CaseFile }) {
  const { sender, entities } = file;
  const list = (texts: readonly (string | null)[]) => {
    const text = texts.filter((part) => part !== null && part !== "").join(", ");
    return text === "" ? null : <UntrustedText text={text} />;
  };
  const intents = file.intents
    ? [file.intents.primary, ...file.intents.secondary].map(({ intent }) => intent)
    : [];
  return (
    <Facts
      items={[
        ["Created", <TimeText key="created" value={file.created_at} />],
        ["Reasons", list(file.reasons.map(reasonText))],
        ["Flags", list(file.flags.map((flag) => labelOf("flag", flag).text))],
        ["Signals", list(file.signals.map(reasonText))],
        ["About", list(intents.map((intent) => intent && codeWords(intent)))],
        ["Sender", list([sender.from_header])],
        ["Answers go to", list([sender.reply_to])],
        ["Sender verified", sender.verified ? "Yes" : "No"],
        ["Not verified because", list(sender.verification_reasons.map(reasonText))],
        [
          "References",
          list([
            ...entities.so_numbers,
            ...entities.po_numbers,
            ...entities.invoice_numbers,
            ...entities.bl_numbers,
            ...entities.container_numbers,
          ]),
        ],
        [
          "Proposed actions",
          list(
            file.proposed_actions.map((action) =>
              [
                action.action_type && codeWords(action.action_type),
                action.tier,
                action.entity_id,
                action.amount && formatMoney(action.amount),
              ]
                .filter(Boolean)
                .join(" "),
            ),
          ),
        ],
        [
          "Verdicts",
          list(
            file.verdicts.map(
              (verdict) =>
                `${codeWords(verdict.policy_id ?? "no policy")} ${verdict.policy_version ?? ""}: ${codeWords(verdict.decision ?? "none")} (${verdict.rule_ids.join(" ")})`,
            ),
          ),
        ],
      ]}
    />
  );
}
