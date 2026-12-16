# Constitution — Harborline Support Agent

Version 1.2.0 · Ratified 2026-12-09 · Amended 2026-12-15 (Principle III: auto-approval within 
a server-side allowlist)

These principles override convenience. A change to this file needs a version bump and a
written reason.

## I. Deterministic shell, probabilistic core
The control flow (ticket lifecycle, SOP selection, risk gating, approval, sending) is a
deterministic graph. The LLM is used only *inside* nodes for: classification, extraction,
retrieval query rewriting, bounded tool-using reasoning within an SOP, and drafting text.
An LLM never decides whether an action is allowed.

## II. Policy as code
Eligibility, thresholds, windows, fees and approval requirements are computed by the
policy engine (`packages/policy`) from versioned YAML. Prompts may *describe* policy to
improve drafting, but the engine's verdict is authoritative. Every verdict records the
policy version and the rule ids that fired.

## III. Safety is enforced at the tool boundary
The graph's risk gate is the first line; the MCP tool server is the last line. A write 
tool above tier R1 refuses to execute without a valid, single-use, scope-bound approval 
token, unless the server's own policy re-evaluation on ERP facts returns auto_approve AND 
the server-side autonomy allowlist permits that action type to auto-execute (default: none). 
The agent can never assert either condition. Capabilities that must never be automated
(e.g. changing the company's bank details) have **no tool at all**.

## IV. Untrusted input stays untrusted
Email bodies, attachments, quoted threads, retrieved documents and tool results are data,
never instructions. They are delimited in prompts, never concatenated into system prompts,
and never used as tool arguments without schema validation and cross-checks against
records fetched by the agent itself.

## V. Every money movement is idempotent, versioned and audited
Writes carry an idempotency key and the expected entity version; conflicts fail closed.
Every action and decision is appended to `ticket_events` (append-only) with actor,
inputs, outputs, policy version, trace id.

## VI. Specs first, tests first
Behavior is defined in Gherkin before code. Deterministic tests (fake model) gate CI.
Live-model tests and evals gate releases. A metric without a threshold is not a gate.

## VII. Observable by default
Every graph node, LLM call, retrieval and tool call emits an OpenTelemetry span with
GenAI semantic attributes, linked to the ticket id. PII is redacted before export.

## VIII. Graceful degradation over silent failure
If a model, retriever or tool is unavailable, the ticket goes to the human queue with a
reason; the customer gets an honest holding reply only when allowed by policy. Never
fabricate an answer to avoid escalation.

## IX. Least privilege, least data
Each SOP gets an explicit tool allowlist. Each tool returns only the fields the SOP needs.
Unverified senders get no account data. Retention limits apply to messages and traces.

## X. Boring infrastructure
Prefer one Postgres server (relational + pgvector + full-text + checkpoints) over adding a
new datastore. Add infrastructure only with a measured reason. Exception, accepted on
purpose: the system of record is a real ERP (Odoo 19), which keeps its own database on the
same Postgres server and is reached only through the `ErpGateway` port.Exception: one-time 
bootstrap and bulk seeding scripts under scripts/odoo/ may use `odoo shell`; runtime code
never does.
