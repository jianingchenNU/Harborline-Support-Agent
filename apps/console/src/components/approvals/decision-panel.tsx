"use client";

import { type MouseEvent, type ReactNode, useId, useState } from "react";

import { api, ApiError, type ApiPath } from "@/api/client";
import { useUser } from "@/api/session";
import type {
  ApprovalDetail,
  DecisionBody,
  DecisionResult,
  Money,
  TicketDetail,
} from "@/api/types";
import { ActionLine } from "@/components/approvals/action-list";
import { ConfirmPanel } from "@/components/confirm-panel";
import { ConflictNotice } from "@/components/conflict-notice";
import { ReplyEditor } from "@/components/reply-editor";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { MoneyText } from "@/components/values";
import { useDecision } from "@/hooks/use-decision";
import { LOCAL_DEMO_ONLY, useSwitchedOff } from "@/hooks/use-public-demo";
import { type EditableAmount, editableAmounts, parseAmount } from "@/lib/approval-amount";
import { type Offer, offerFor, reviewedVersion, revisionOf } from "@/lib/approval-keys";
import { changedText, type ReplyInput, splitSignature } from "@/lib/reply-text";
import { ticketPath } from "@/lib/ticket-links";

type Kind = DecisionBody["decision"];
/** A decision without its revision: that one is always the revision the person looked at. */
type Input = Omit<DecisionBody, "revision">;

export const approvalPath = (id: string): ApiPath => `/v1/approvals/${encodeURIComponent(id)}`;

/** The decision of one person. Stays on the page after it, so that every answer can be read. */
export function DecisionPanel({
  approval,
  ticket,
}: {
  approval: ApprovalDetail;
  ticket: TicketDetail | undefined;
}) {
  const offer = offerFor(useUser(), approval, ticket);
  const decision = useDecision({
    version: reviewedVersion(approval),
    send: (input: Input, version) => sendDecision(approval.id, input, version),
    reload: ["/v1/approvals", ticketPath(approval.ticket_id)],
  });
  const { state } = decision;

  if (state.status === "done") {
    return (
      <div role="status" className="grid justify-items-start gap-2">
        <p>{doneText(state.result)}</p>
        {state.result.status === "awaiting_approval" && offer.change && (
          <Button variant="outline" size="sm" onClick={decision.decideAgain}>
            Make another decision…
          </Button>
        )}
      </div>
    );
  }
  return (
    <div className="grid gap-3">
      <ConflictNotice
        decision={decision}
        onClose={offer.approve || offer.change ? undefined : decision.decideAgain}
      />
      {offer.note && <p>{offer.note}</p>}
      <DecisionForm
        key={decision.formKey}
        approval={approval}
        offer={offer}
        locked={decision.locked}
        sending={state.status === "sending"}
        refused={state.status === "refused" ? state.error : null}
        onDecide={(input) => void decision.decide(input)}
      />
    </div>
  );
}

async function sendDecision(
  id: string,
  input: Input,
  version: string | number,
): Promise<DecisionResult> {
  const body: DecisionBody = { ...input, revision: revisionOf(version) };
  const result = await api<DecisionResult | undefined>("POST", `${approvalPath(id)}/decision`, {
    body,
  });
  // A 200 that does not say what happened is an unknown outcome, never a success.
  if (!["awaiting_approval", "approved", "rejected", "taken_over"].includes(result?.status ?? "")) {
    throw new ApiError(200, "unreadable_answer");
  }
  return result as DecisionResult;
}

function doneText(result: DecisionResult): string {
  if (result.status === "awaiting_approval") {
    const missing = result.keys_missing.join(", ");
    return `Your key is recorded. Missing: ${missing}. A different person must give the next one.`;
  }
  const text = {
    approved: "Approved. No key is missing.",
    rejected: "Rejected. The proposed action will not be carried out.",
    taken_over: "You took this ticket over. The agent does nothing on it any more.",
  }[result.status];
  return result.resume_enqueued
    ? text
    : `${text} The agent's run continues a little later; do not decide again.`;
}

function DecisionForm({
  approval,
  offer,
  locked,
  sending,
  refused,
  onDecide,
}: {
  approval: ApprovalDetail;
  offer: Offer;
  locked: boolean;
  sending: boolean;
  refused: ApiError | null;
  onDecide: (input: Input) => void;
}) {
  const [open, setOpen] = useState<Kind | null>(null);
  const [closed, setClosed] = useState<Kind | null>(null); // whose button gets the focus back
  const editable = editableAmounts(approval);
  const switchedOff = useSwitchedOff();
  const offered: Readonly<Record<Kind, boolean>> = {
    approve: offer.approve,
    edit: offer.change && editable.length > 0,
    reject: offer.change,
    takeover: offer.change,
  };

  // An open form stays while an answer is outstanding or unread (locked). It goes when the
  // decision is not offered any more, for example because another person gave this key.
  if (open !== null && (offered[open] || locked)) {
    const form: FormProps = {
      approval,
      locked: locked || !offered[open],
      sending,
      refused,
      onDecide,
      onCancel: () => {
        setClosed(open);
        setOpen(null);
      },
    };
    if (open === "edit") return <EditForm {...form} editable={editable} />;
    return <SimpleForm {...form} kind={open} />;
  }

  const buttons = (["approve", "edit", "reject", "takeover"] as const).filter(
    (kind) => offered[kind],
  );
  if (buttons.length === 0) return null;
  const off = (kind: Kind) => switchedOff && (kind === "edit" || kind === "reject");
  return (
    <div className="flex flex-wrap gap-2">
      {buttons.map((kind) => (
        <Button
          key={kind}
          variant={kind === "approve" ? "default" : "outline"}
          disabled={locked || off(kind)}
          autoFocus={closed === kind}
          onClick={() => setOpen(kind)}
        >
          {OPEN_TEXT[kind]}
        </Button>
      ))}
      {buttons.some(off) && (
        <p className="w-full text-sm">
          “Reject”, “Change the amount” and “Draft with AI” {LOCAL_DEMO_ONLY}
        </p>
      )}
    </div>
  );
}

const OPEN_TEXT: Readonly<Record<Kind, string>> = {
  approve: "Approve…",
  edit: "Change the amount…",
  reject: "Reject…",
  takeover: "Take over…",
};

interface FormProps {
  approval: ApprovalDetail;
  locked: boolean;
  sending: boolean;
  refused: ApiError | null;
  onDecide: (input: Input) => void;
  onCancel: () => void;
}

const SIMPLE = {
  approve: { title: "Approve this?", button: "Yes, approve", comment: "Comment (optional)" },
  reject: { title: "Reject this?", button: "Yes, reject", comment: "Reason" },
  takeover: {
    title: "Take this ticket over?",
    button: "Yes, take over",
    comment: "Comment (optional)",
  },
} as const;

/** Approve, reject and takeover: the confirmation has the only field, a comment. */
function SimpleForm({
  kind,
  approval,
  locked,
  sending,
  refused,
  onDecide,
  onCancel,
}: FormProps & { kind: keyof typeof SIMPLE }) {
  const [comment, setComment] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const text = SIMPLE[kind];
  // The draft the form began with: another one locks the form until the person begins again.
  const [draft] = useState(approval.draft_reply);
  const stored = splitSignature(draft?.body_text ?? "");
  const [reply, setReply] = useState<ReplyInput>({ text: stored.text, confirmed: [] });
  const editable = kind === "approve" && draft !== null && replyStep(approval) === "now";

  function confirm(): void {
    if (kind === "reject" && comment.trim() === "") {
      setProblem("Give a reason for the rejection.");
      return;
    }
    setProblem(null);
    onDecide({
      decision: kind,
      comment: comment.trim(),
      ...(editable && changedText(draft.body_text, reply)),
    });
  }

  return (
    <ConfirmPanel title={text.title}>
      <ExampleNote approval={approval} />
      <ul className="list-disc pl-5">
        {approval.actions.map((action, index) => (
          <li key={index}>
            <ActionLine action={action} />
          </li>
        ))}
      </ul>
      <p className="text-sm">{effectText(kind, approval)}</p>
      {kind === "approve" && replyStep(approval) === "later" && (
        <p className="text-sm">The reply to the buyer can be changed at the last step.</p>
      )}
      {editable && (
        <>
          <p className="text-sm">
            You can change the reply. The agent then keeps your text and writes no other one.
          </p>
          <ReplyEditor
            ticketId={approval.ticket_id}
            target={{ approval_id: approval.id }}
            value={reply}
            onChange={setReply}
            signature={stored.signature}
            refused={refused}
            locked={locked}
          />
        </>
      )}
      <TextField
        label={text.comment}
        value={comment}
        onChange={setComment}
        problem={problem}
        locked={locked}
        multiline
      />
      <Buttons
        confirm={text.button}
        danger={kind !== "approve"}
        locked={locked}
        sending={sending}
        onConfirm={confirm}
        onCancel={onCancel}
      />
    </ConfirmPanel>
  );
}

/** The reply is changed at the last approval: not before another key, nor at step 1 of a claim. */
function replyStep(approval: ApprovalDetail): "now" | "later" {
  const more = approval.actions.some(({ follow_up }) => Boolean(follow_up));
  return more || approval.keys_missing.length > 1 ? "later" : "now";
}

function effectText(kind: keyof typeof SIMPLE, approval: ApprovalDetail): string {
  if (kind === "reject") return "None of this is carried out, and the request ends.";
  if (kind === "takeover") {
    return "The agent stops on this ticket, every waiting request of it ends, and you can no longer approve anything on it.";
  }
  if (approval.ticket_flags.includes("example")) return "Your key is recorded.";
  return approval.keys_missing.length > 1
    ? "You give one key. A different person must give the next one before anything is carried out."
    : "You give the last missing key. The agent then carries this out.";
}

/** First the amount and the reason, then a second step with exactly the amount that is sent. */
function EditForm({
  approval,
  editable,
  locked,
  sending,
  onDecide,
  onCancel,
}: FormProps & { editable: readonly EditableAmount[] }) {
  const selectId = useId();
  const [index, setIndex] = useState(editable[0]?.index);
  const [typed, setTyped] = useState("");
  const [comment, setComment] = useState("");
  const [problems, setProblems] = useState<{ amount?: string; comment?: string }>({});
  const [checked, setChecked] = useState<Money | null>(null);
  const target = editable.find((item) => item.index === index);
  if (target === undefined) return null;
  const { action, current, proposed } = target;

  function check(): void {
    const parsed = parseAmount(typed, { current, proposed });
    const reason = comment.trim() === "" ? "Give a reason for the change." : undefined;
    setProblems({ amount: "problem" in parsed ? parsed.problem : undefined, comment: reason });
    if ("amount" in parsed && reason === undefined) setChecked(parsed.amount);
  }

  if (checked !== null) {
    const changed = { ...action, payload: { ...action.payload, amount: checked } };
    return (
      <ConfirmPanel key="confirm" title="Change the amount and approve?">
        <ExampleNote approval={approval} />
        <ul className="list-disc pl-5">
          {approval.actions.map((other, position) => (
            <li key={position}>
              <ActionLine action={position === target.index ? changed : other} />
              {position === target.index && (
                <>
                  {" instead of "}
                  <MoneyText value={current} />
                </>
              )}
            </li>
          ))}
        </ul>
        <p className="text-sm">
          The policy checks the new amount. If it passes, yours is the first key for it
          {approval.keys_given.length > 0 && ", and the keys given so far no longer count"}.
        </p>
        <Buttons
          confirm="Yes, change and approve"
          locked={locked}
          sending={sending}
          onConfirm={() =>
            onDecide({
              decision: "edit",
              comment: comment.trim(),
              edited_action: { action_index: target.index, amount: checked },
            })
          }
          cancel="Back"
          onCancel={() => setChecked(null)}
        />
      </ConfirmPanel>
    );
  }
  return (
    <ConfirmPanel key="input" title="Change the amount">
      {editable.length > 1 && (
        <div className="grid gap-2">
          <Label htmlFor={selectId}>Action</Label>
          <select
            id={selectId}
            value={index}
            disabled={locked}
            onChange={(event) => {
              setIndex(Number(event.target.value));
              setTyped("");
              setProblems({});
            }}
            className="h-9 rounded-md border border-input bg-background px-2"
          >
            {editable.map((item) => (
              <option key={item.index} value={item.index}>
                Action {item.index + 1}: {item.action.action_type.replaceAll("_", " ")}
              </option>
            ))}
          </select>
        </div>
      )}
      <p>
        <ActionLine action={action} />
      </p>
      <p className="text-sm">
        At most <MoneyText value={proposed} />, as the agent proposed.
      </p>
      <TextField
        label={`New amount in ${proposed.currency}`}
        value={typed}
        onChange={setTyped}
        problem={problems.amount}
        locked={locked}
      />
      <TextField
        label="Reason"
        value={comment}
        onChange={setComment}
        problem={problems.comment}
        locked={locked}
        multiline
      />
      <Buttons
        confirm="Check the change"
        locked={locked}
        sending={sending}
        onConfirm={check}
        onCancel={onCancel}
      />
    </ConfirmPanel>
  );
}

function ExampleNote({ approval }: { approval: ApprovalDetail }) {
  if (!approval.ticket_flags.includes("example")) return null;
  return <p className="font-medium">Example, no agent run: nothing is carried out after this.</p>;
}

function TextField({
  label,
  value,
  onChange,
  problem,
  locked,
  multiline = false,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  problem: string | null | undefined;
  locked: boolean;
  multiline?: boolean;
}) {
  const id = useId();
  const shared = {
    id,
    value,
    readOnly: locked,
    "aria-invalid": Boolean(problem),
    "aria-describedby": problem ? `${id}-problem` : undefined,
  };
  return (
    <div className="grid gap-2">
      <Label htmlFor={id}>{label}</Label>
      {multiline ? (
        <Textarea {...shared} maxLength={1000} onChange={(event) => onChange(event.target.value)} />
      ) : (
        <Input
          {...shared}
          inputMode="decimal"
          autoComplete="off"
          onChange={(event) => onChange(event.target.value)}
        />
      )}
      {problem && (
        <p id={`${id}-problem`} role="alert" className="text-sm text-destructive">
          {problem}
        </p>
      )}
    </div>
  );
}

function Buttons({
  confirm,
  cancel = "Cancel",
  danger = false,
  locked,
  sending,
  onConfirm,
  onCancel,
}: {
  confirm: ReactNode;
  cancel?: string;
  danger?: boolean;
  locked: boolean;
  sending: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  return (
    <div className="flex gap-2">
      <Button
        type="button"
        variant={danger ? "destructive" : "default"}
        disabled={locked}
        onClick={(event: MouseEvent) => {
          // The second click of a double click on the button before may land here.
          if (event.detail <= 1) onConfirm();
        }}
      >
        {sending ? "Sending your decision…" : confirm}
      </Button>
      <Button type="button" variant="outline" disabled={locked} onClick={onCancel}>
        {cancel}
      </Button>
    </div>
  );
}
