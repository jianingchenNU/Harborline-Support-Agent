# M5b — detailed design: approvals, token minting, resume, escalation, SLA cron, sweeper

Status: design, revision 2 after design review round 1 (FAIL) of 2026-12-20. Branch
`m5b-approvals`, base 529e2cd (M5a with the owner ruling on decision 38 and the three reviewer
items). No M5b code exists yet. This file is the source the test-author and implementer briefs
quote; where it changes a contract, §12 lists the edit the implementation makes. §13 maps every
review finding to the section that answers it. The researcher's second-round answers (R-1…R-4,
§0) are folded in; no line is pending.

Sources read: AGENTS.md; constitution 1.2.0; spec.md; plan.md §4 (4.1–4.6), §7, §9, §10, §12,
§13; tasks.md (M5, gate M5b line 98, M6, M7); changelog v1.1.15–v1.1.18 (agent decisions 1–41);
contracts agent-state.md, rest-api.md, mcp-tools.md; features 06 and 07; the code of
`agent.graph`, `agent.risk`, `agent.nodes.risk_gate`, `agent.sop.*`, `agent.pipeline`,
`agent.deps`, `worker.main`, `api.inbound`, `commerce_mcp.{tokens,writes}`, `policy.actions`,
`infra/compose.dev.yml`, `infra/postgres/{bootstrap.sql,init/10-databases.sh}`, app migration
0005, `tests/fakes/deployed.py`, `scripts/approval_keys.py`; the M5 plan file ("M5b outline",
"Approver authentication before M7").

---

## 0. Binding rules (quoted verbatim)

**Owner ruling 5 (2026-12-18):** "M5b approver auth direction accepted: tokens prefixed `hlpat_`,
never logged, user id on every decision event." Final ruling on the detailed M5b plan.

**Owner mandate (2026-12-19), M5b:** "Approver auth points 1–7 + hlpat_; never unauthenticated;
above USD 2,000 two distinct users. Signing key readable by the API only; worker/agent can neither
mint nor approve. Revalidate on fresh ERP facts. Before writing M5b code: write the detailed M5b
plan into the repository and run gate-reviewer on that design (security points above,
exactly-once execution after resume, no token in checkpoints or logs). Fix the plan until it
passes, then implement. Auto-execution allowlist empty by default; no real money path."

**Hard limits:** "no change to features/ or the constitution; no weakened guard/test; no live model
spend in M5b (M5b is deterministic; templated holding reply); money int minor units; Odoo only via
erp_gateway; node names are a public contract (new nodes listed in plan §4.6; none renamed); every
write tool: risk tier, idempotency_key, SOP allowlist, approval-path scenario."

**Ruling C:** "lg_checkpoints accessible by app_worker only; the approval token is never in a
checkpoint (resume value carries only the approval id)."

**Ruling B:** "fenced lease; exactly-once node effects (app.graph_node_effects)."

**Agent decision 40 (open):** "when one proposed action is invalid, valid actions skip risk_gate —
M5b must decide (safest: gate them too)." Decided in §4.2 (D4): gate them too.

**Approver authentication points 1–7** (M5 plan, direction accepted 2026-12-18) are designed in
§2–§5: (1) users + `hlpat_` personal access tokens; (2) no anonymous approval, 401; (3) role
checks, requester/taker 403, two distinct user ids above USD 2,000; (4) signing key in `api`
only, static tests; (5) DB roles split, worker cannot write decisions or status or read the token
column except through a filtered view; (6) mint at the last key with `ver`/`ph` of what the
approver saw, ≤ 15 min, never in a checkpoint; (7) revalidation on fresh ERP facts, void +
new request, 422 `edit_exceeds_proposed_amount`.

### Verified third-party facts this design relies on (researcher, 2026-12-20)
- **LG1** LangGraph 1.3.4: on resume the node containing `interrupt()` re-runs from its start
  (types.py:976-990); code before `interrupt()` must be idempotent.
- **LG2** Several interrupts in one node match resume values by order (types.py:1090-1100).
- **LG3** The resume value is stored as a pending write (RESUME, idx -4) in `checkpoint_writes`
  (pregel/_io.py:56-75, checkpoint/postgres/base.py:149-156): it must never contain a secret.
- **LG4** `aget_state(config).next` and `.tasks[*].interrupts` (`Interrupt.value`, `.id`) read the
  pending interrupt.
- **LG5** `durability="sync"` persists before the next step and must be passed explicitly; "the
  interrupt is flushed before `ainvoke` returns" is NOT documented → tested on Postgres (T-RES-3).
- **LG6** `Command(resume=…)` with a dict is an interrupt-id map → resume with
  `{interrupt.id: value}` or a non-dict.
- **ARQ1** arq 0.28.0 `cron(coroutine, *, name, hour, minute, second=0, run_at_startup=False,
  unique=True, job_id=None, timeout, keep_result=0, max_tries=1)`; the unique cron id
  `name:unix_ms(next_run)` dedups across workers.
- **ARQ2** `enqueue_job(_job_id=…)` returns None while the job or its result key exists.
- **ARQ3** `Retry(defer)` needs `retry_jobs` and `max_tries > 1` (cron default 1).
- **PG1** PostgreSQL 17: column grants `GRANT SELECT (col, …)`; a column-level REVOKE does not
  narrow a table-level grant — revoke the table-level privilege and grant the columns.
- **PG2** A default view runs base-table access as the view owner (a role without the column can
  read it through an owner view it has SELECT on); `security_invoker=true` uses the caller's
  privileges; `security_barrier` only orders predicate evaluation.
- **MCP1** commerce-mcp `tokens.py` verifies EdDSA tokens (kid in the JWKS KeySet; aud
  `commerce-mcp`, iss `harborline-api`; claims iss, aud, iat, nbf, exp, jti, apr_id, ticket_id,
  action_type, entity_type, entity_id, amount_minor, currency, idk, ver, ph, approver_ids,
  approver_roles; exp − iat ≤ 900 s, leeway 30 s; approver_roles ⊆ {supervisor, finance};
  `check_scope` compares action_type, entity_type, entity_id, amount, ticket_id, idk, ver, ph;
  jti single-use in the store). No minting code exists yet.
- **PY1** `secrets.token_urlsafe(32)` → 43 characters; SHA-256 digests compared with
  `hmac.compare_digest`.

**Researcher answers of 2026-12-20, second round** (installed sources, an `InMemorySaver` script
`scratchpad/research-r2/t.py`, PostgreSQL 17 documentation):
- **R-1** New input on a thread with a pending interrupt is NOT a resume: it is applied as a new
  step, the interrupting node re-runs and raises a NEW interrupt with a new id
  (`_loop.py:985-995`). `ainvoke(None)` re-runs the node and re-raises the SAME pending interrupt
  (same id). → D1 (no input run on a parked thread) is required, not optional.
- **R-2** After a crash once `Command(resume={id: v})` stored its RESUME write: (a) `aget_state`
  shows `next` = the node and the answered interrupt STILL listed in `tasks[0].interrupts`, plus
  `tasks[0].error`; the list empties only when the task finished (`_task_status.py:93-98`);
  (b) `ainvoke(None)` re-runs the node once, `interrupt()` returns the STORED value, no new
  interrupt; (c) a second `Command(resume={same_id: other})` also re-runs and the STORED value
  wins; after completion a further resume with that id is a no-op. → the resume job always uses
  `Command(resume={interrupt.id: approval_id})` for the listed interrupt; it is idempotent.
- **R-3** A failed task's exception is stored as `repr(exc)` (class and args, no traceback) in
  `checkpoint_writes` (`serde/jsonplus.py:591-592`, `_runner.py:596-611`), cleared after a later
  success. → any exception that can leave `execute_actions` must be token-free (§9, B4).
- **R-4** PostgreSQL 17: (a) `SELECT … FOR UPDATE` needs SELECT on the columns used and UPDATE on
  at least one column (column UPDATE suffices); (b) `DELETE … WHERE col` needs DELETE and SELECT
  on `col`; (c) INSERT needs INSERT on the listed columns; any `ON CONFLICT` (also `DO NOTHING`)
  needs SELECT on the conflict-target columns and on columns read in SET/WHERE, `DO UPDATE` needs
  UPDATE on the updated columns; (d) `ALTER DEFAULT PRIVILEGES` affects only future objects
  created by the named role (`FOR ROLE r`, default the current role); a per-schema REVOKE cannot
  remove a global default; (e) with a column list only INSERT on those columns is needed, omitted
  columns get their default or null, a BEFORE row trigger can change or refuse the row; whether
  EXECUTE on the trigger function is rechecked at fire time is NOT documented → trigger functions
  are owned by the table owner `app` and a test fires them as each runtime role; (f) SQLAlchemy
  2.1.10 `hide_parameters=True` replaces parameters in logs and in `StatementError` text with
  "[SQL parameters hidden due to hide_parameters=True]", the statement text is still shown, and
  the driver's own message (asyncpg DETAIL `Key (x)=(val)`) is probably NOT scrubbed → no secret
  is ever stored in a unique or constrained column (§2.2, §2.6) and a test forces each violation
  and scans the log.

Facts still unverified and designed around: §11.2.

**Owner ruling on agent decision 38 (2026-12-20, in force; replaces the "classifier only" wording
of ruling 5):** the context rule is about WHICH message is read — the message being processed may
be read by any model step that processes it, always as untrusted content; earlier messages reach
a model only when their sender is a verified contact of the ticket's buyer. M5b adds no model step
and changes no model request (D-NOMODEL, §4.9); the case file (§6.3) stores headers and ids, never
text for a model.

**Owner rule (2026-12-20):** a result below a gate is never a reason to stop: it is committed as
measured, the gate recorded "not met, as measured" with a follow-up task, and work continues. M5b
applies it to the SOP-eval re-replay (§4.9).

---

## 1. Scope

### 1.1 Tasks
| Task | Content | Section |
|---|---|---|
| M5.4 | users + PATs (CLI), DB role split, approval tables, approval API, token minting, `request_approval` / `await_approval` (interrupt), resume job, `revalidate`, `execute_actions`, takeover | §2–§5, §9, §10 |
| M5.5 | `escalate` node (R4 intents, sanctions hit, verdict `escalate`, `bec_suspected` once a detector sets it), case file, supervisor watcher, takeover endpoint | §6 |
| M5.6 | arq cron: remind at 50 % of the approval SLA, reassign to the pool at 100 %, at most one templated holding reply per ticket | §7 |
| M5.7 | sweeper cron: re-enqueue unprocessed messages older than N minutes and approved-but-not-resumed approvals; no double run | §8 |

Split for commits (test commit, then implementation commit, per AGENTS.md and the M1 commit
convention): M5.4a data model + roles + users CLI + PAT auth; M5.4b approval API + minting;
M5.4c graph nodes + resume job + exactly-once execution; M5.4d secrets and static tests;
M5.4e claims/overpayment proposal fixes needed by the bound scenarios (§4.7); M5.5; M5.6; M5.7.

### 1.2 Scenario binding (must match tasks.md:98)
| Feature | Scenario | M5b | Bound by task |
|---|---|---|---|
| 06 | Edit cannot increase the amount | bound | M5.4b |
| 06 | Large refunds need two keys | bound | M5.4b + M5.4c + M5.4e |
| 06 | Requester cannot approve their own request | bound | M5.4b (+ takeover, §6.4) |
| 06 | Stale state is revalidated before executing | bound | M5.4c |
| 06 | Approval SLA reminder and reassignment | bound | M5.6 |
| 06 | Pending approvals survive a worker restart | bound (+ SIGKILL integration test T-RES-1) | M5.4c |
| 07 | Request to change bank details is escalated with no reply | bound | M5.5 |
| 07 | Legal and chargeback language escalates (both example rows) | bound | M5.5 |
| 07 | Sanctions screening hit blocks commitments | bound | M5.5 (+ §6.2 screening) |
| 06 | Small in-policy claim is auto-approved within the L3 band | deferred M6 (reply step) | — |
| 06 | Refund above the auto band waits for supervisor approval | deferred M6 (draft reply in the approval) | — |
| 06 | Supervisor approves and the agent resumes | deferred M6 (reply sent, `resolved`) | — |
| 06 | Approver edits the amount downward | deferred M6 (reply states the amount) | — |
| 06 | Rejection leads to a policy-based decline draft | deferred M6 (decline draft) | — |
| 06 | four token scenarios (reject without token, replay, scope mismatch, idempotent retry) | already bound in M2 | — |
| 07 | Buyer asks to pay a "new Harborline account" | deferred M6 (`bec_suspected` detector, M6.2) | — |
| 07 | Lookalike domain is flagged | deferred M6 (draft) | — |
| 07 | The tool server has no capability to change bank details | already bound in M2 | — |
| 05 | Same flow works in portal chat with streaming | M9.3 | — |

`tests/bdd/test_feature_collection.py` DEFERRED loses exactly the nine M5b rows above; the M6
rows stay. No step of a bound scenario is passed by a placeholder (scenario binding rule,
changelog v1.1.15). Background steps of 06 are bound for real: users `sam`, `fei`, `lee` are rows
of `app.users` (§2.1); "intent `damage_claim` has autonomy L3" is an autonomy override injected
through `GraphDeps.autonomy_for` (§4.8), not a registry edit.
**As built (changelog v1.1.19, pending owner review):** `DEFERRED` never held 05/06/07 rows, so
it lost none; the M5.4f test commit (f34cfdc) then listed the M6-deferred scenarios of 05, 06 and
07 in `DEFERRED` with their target task. `GraphDeps.autonomy_for` was first not built; M5.4f
built it (§4.8), so the 06 autonomy step reaches the graph's risk gate for real.

### 1.3 Out of scope (unchanged owners)
Drafting, guards and sending (M6; the outbound port keeps refusing at runtime until M6.3); the
console and login (M7; PAT issuance stays a CLI); autonomy settings table (M7.3); per-ticket
budget accounting (`budget_exceeded` stays `False`, agent decision 37 → M8.1, §11.1 Q-12);
production secrets (M9.2).

---

## 2. Data model and migration 0006

One app migration `0006_approvals_users` (Revises 0005). pg-bootstrap gains role `app_api`
(password `APP_API_DB_PASSWORD`, `GRANT CONNECT ON DATABASE harborline`, `REVOKE CREATE ON SCHEMA
public`), created like `app_worker`. Migration 0006 calls `require_role` for `app_api` and
`app_worker` and stops with the 0005-style message when either is missing. Money columns are
`bigint` minor units + `char(3)` currency; every timestamp is `timestamptz` (UTC).

### 2.1 `app.users`
| Column | Type | Rule |
|---|---|---|
| id | uuid PK | `gen_random_uuid()` |
| email | text UNIQUE | lower-cased, ASCII (CHECK `email = lower(email)`) |
| name | text | |
| roles | text[] | CHECK `roles <@ ARRAY['specialist','supervisor','finance','compliance','admin']` and non-empty |
| active | boolean | default true |
| created_at | timestamptz | default now() |

Roles are read from this table on every request, never from a token (point 1). M7 replaces
issuance with login and keeps the table.

### 2.2 `app.personal_access_tokens`
| Column | Type | Rule |
|---|---|---|
| id | uuid PK | |
| user_id | uuid FK users | |
| token_sha256 | char(64) UNIQUE | lower-case hex SHA-256 of the full token string (`hlpat_` included) |
| label | text | operator's note, ≤ 100 chars |
| created_at | timestamptz | |
| expires_at | timestamptz | CHECK `expires_at <= created_at + interval '30 days'` |
| revoked_at | timestamptz NULL | set by the CLI; never cleared |

Token format: `hlpat_` + `secrets.token_urlsafe(32)` (PY1: 43 chars) = 49 chars, regex
`^hlpat_[A-Za-z0-9_-]{43}$`. Shown once on stdout by the CLI, stored only as SHA-256, never
logged (§9). Valid iff digest found, `hmac.compare_digest(stored, computed)` (PY1), `revoked_at
IS NULL`, `expires_at > now()`, user `active`.

CLI `scripts/users.py` (operator; connects with the host-side `DATABASE_URL`, role `app`, the
owner): `create --email --name --roles r1,r2`; `issue-token --email --label [--days N≤30]`
(prints the token once to stdout with `print`, never through a logger; prints nothing else that
contains it); `list-tokens --email` (id, label, created, expires, revoked; never the digest);
`revoke-token --id`; `deactivate --email`. Every command writes one `ticket_events`-independent
audit line to stdout only; no event table for users in M5b (M7 adds an audit for admin changes,
FR-ADM-02).

**PAT audit (N10).** Issuance and revocation are also written to the append-only
`app.pat_audit (id, pat_id, user_id, action issued|revoked|expired_on_use, actor, at)` by
`scripts/users.py` (as `app`), in the same transaction as the PAT row, and `expired_on_use` by the
API's auth dependency (`app_api` INSERT, N-R2-1). A `BEFORE INSERT` trigger (owned by `app`)
refuses any row from `current_user = 'app_api'` whose action is not `expired_on_use`; a partial
unique index on (pat_id) WHERE action = 'expired_on_use' allows at most one such row per PAT, and
the API inserts with `ON CONFLICT DO NOTHING` (R-4c: `app_api` holds SELECT on the conflict-target
column `pat_id` and `action`, which its table SELECT covers). T-ROLE-3: `app_api` inserting
`issued`/`revoked` → refused; a second `expired_on_use` for a PAT → no row, no error. UPDATE/DELETE/TRUNCATE
refused by trigger; never the token or its digest. stdout keeps the one-time print of the token.

### 2.3 `app.approval_requests` (one row per approval round of a message run)
| Column | Type | Written by | Rule |
|---|---|---|---|
| id | uuid PK | worker | `uuid5(APPROVAL_NS, f"{message_id}:{round}")` — deterministic, so a replayed `request_approval` cannot create a second row |
| ticket_id | uuid FK | worker | |
| message_id | uuid FK | worker | UNIQUE (message_id, round) |
| round | int | worker | 0, 1, 2 (cap 3 rounds, §4.6) |
| thread_id | text | worker | the LangGraph thread (§4.1, D1) |
| checkpoint_ns | text | worker | `""` (main graph) |
| node | text | worker | `await_approval` (plan §4.6 rule 2: deploy refuses removal while pending) |
| buyer_id | text | worker | acting buyer of the run (needed for `payload_hash` on edit) |
| actions | jsonb | worker | the proposed actions of the round (ProposedAction JSON: payload, `expected_version`, `approval_version`, `payload_hash`, `idempotency_key`, `tier`, `sop_ordinal`); immutable |
| verdicts | jsonb | worker | PolicyVerdict per action (by `sop_ordinal`) |
| policy_facts | jsonb | worker | the typed policy input facts per action (for edit re-evaluation, §3.4); ids and amounts, no email text |
| approvers_required | text[] | worker; API may only widen (§3.4) | gate approvers ∩ {supervisor, finance}; CHECK non-empty, ⊆ {supervisor, finance} |
| tier | text | worker | max tier of the round's actions (R1/R2/R3) |
| sla_business_hours | int | worker | 4 for R1/R2, 8 for R3 (FR-HITL-06; R1 treated as R2) |
| requested_at, remind_at, due_at | timestamptz | worker | `BusinessCalendar` (spec A3): remind = requested + h/2, due = requested + h |
| assigned_to | text | worker (request, reassign) | `user:<uuid>` or `pool:<role>` (§7.2) |
| requested_by_user_id | uuid NULL | API (takeover, §6.4) | NULL = requested by the agent |
| status | text NOT NULL DEFAULT `'awaiting_approval'` | API only | CHECK in (`awaiting_approval`, `approved`, `rejected`, `taken_over`) |
| revision | int NOT NULL DEFAULT 1 | API | +1 per edit |
| approved_actions | jsonb NULL | API | the actions of the current revision (edits applied); what is executed and what the tokens bind |
| decided_at | timestamptz NULL | API | |

**Write protection (B2).** Grants alone are not enough, because a table-level INSERT would let the
worker insert a row that is already `approved` with its own `approved_actions`. Therefore:
1. **Column-level INSERT** for `app_worker` on exactly the worker columns of the table above (id,
   ticket_id, message_id, round, thread_id, checkpoint_ns, node, buyer_id, actions, verdicts,
   policy_facts, approvers_required, tier, sla_business_hours, requested_at, remind_at, due_at,
   assigned_to). `status`, `revision`, `approved_actions`, `decided_at`, `requested_by_user_id`
   are not in the list, so they take their defaults (R-4e). No table-level INSERT (PG1).
2. **`BEFORE INSERT` row trigger** `approval_requests_insert_guard` (function owned by `app`, the
   table owner; R-4e: no reliance on an EXECUTE re-check): refuses the row unless `status =
   'awaiting_approval'`, `revision = 1`, and `approved_actions`, `decided_at`,
   `requested_by_user_id` are NULL — the same row shape whoever inserts (also the owner).
3. **`BEFORE UPDATE` row trigger** `approval_requests_update_guard` (owned by `app`): every worker
   column except `assigned_to` is immutable; `status` changes only `awaiting_approval → approved |
   rejected | taken_over`, never back; `approved` needs a non-null `approved_actions` and
   `decided_at`; `revision` changes only by +1 and only while `awaiting_approval`, together with
   `approved_actions`; `approvers_required` may only grow (`NEW @> OLD`); `requested_by_user_id`
   only NULL → value and only when `OLD.status = 'awaiting_approval'` (the takeover sets it and
   `status = 'taken_over'` in one UPDATE, so the test is on OLD; N-R2-5); `assigned_to` only while `awaiting_approval`. Any
   other change raises (SQLSTATE `check_violation`, a fixed message naming the column, no value).
4. **Closures** (§2.4) and **decisions** (§2.5) keep their own triggers. All trigger functions
   are fired in tests as `app_api`, `app_worker` and `app` (T-ROLE-3).

### 2.4 `app.approval_request_closures` (worker-written terminal facts; INSERT only)
| Column | Type | Rule |
|---|---|---|
| approval_id | uuid PK FK | at most one closure per request |
| status | text | CHECK in (`voided`, `expired`, `consumed`) |
| reason | text | CHECK in (`version_changed`, `verdict_changed`, `approvers_changed`, `policy_rejects`, `amount_above_eligible`, `ticket_not_actionable`, `erp_unavailable`, `token_expired`, `token_spent`, `execution_conflict`, `all_actions_executed`, `execution_refused`, `execution_unconfirmed`) |
| at | timestamptz | DEFAULT now() |

`app_worker` holds INSERT on (approval_id, status, reason) only. A `BEFORE INSERT` trigger (owner
`app`) refuses a closure unless the request's `status = 'approved'` (closures exist only after a
decision; the worker can never close a request that is still awaiting a decision, and never
reopen one), and refuses `consumed` with any reason but `all_actions_executed`. A `BEFORE UPDATE
OR DELETE` row trigger and a `BEFORE TRUNCATE` statement trigger refuse every change (append-only,
as `ticket_events`); no role has UPDATE/DELETE anyway. Why a separate table: point 5 says the
worker has "no UPDATE of `approval_requests.status`"; an INSERT-only table with a one-row PK
gives the worker its three transitions without any UPDATE privilege, and it cannot overwrite an
earlier closure.

**Effective status** (view `app.approval_status`, default owner view, PG2; SELECT for both
`app_api` and `app_worker`): `coalesce(c.status, r.status)`.

| From | To | Who | When |
|---|---|---|---|
| — | awaiting_approval | worker (`request_approval`) | risk gate outcome `approval` |
| awaiting_approval | approved | API | last required key given (tokens minted in the same transaction) |
| awaiting_approval | rejected | API | any approver holding a required role rejects |
| awaiting_approval | taken_over | API | decision `takeover`, or `POST /tickets/{id}/takeover` (§6.4) |
| approved | consumed | worker (`execute_actions`) | every action of the round executed `ok` |
| approved | voided | worker (`revalidate` / `execute_actions`) | fresh facts changed, policy now rejects, ticket no longer agent-actionable (escalated, taken over, flagged), version conflict, token spent, refusal by commerce-mcp |
| approved | expired | worker (`execute_actions`) | a token needed for an unexecuted action is past `expires_at` |
| any other | — | — | refused (`Conflict` in the API; trigger in the DB) |

`voided` and `expired` open a new round (new request, new id) when the fresh verdict is still
approvable (§4.5).

### 2.5 `app.approval_decisions` (API-written, append-only)
| Column | Type | Rule |
|---|---|---|
| id | uuid PK | |
| approval_id | uuid FK | |
| revision | int | the revision the approver saw (request body) |
| user_id | uuid FK users | |
| decision | text | CHECK in (`approve`, `edit`, `reject`, `takeover`) |
| role_key | text NULL | the key this decision gives: `supervisor` \| `finance`; NULL for reject/takeover |
| edited_action | jsonb NULL | `{action_index, amount: {amount_minor, currency}}` for `edit` |
| pat_id | uuid FK personal_access_tokens | the PAT that authenticated the decision (S10) |
| policy_version | text NULL | for `edit`: the policy version of the re-evaluation (S16) |
| comment | text | ≤ 1,000 chars |
| at | timestamptz | |

Unique (approval_id, revision, role_key) where role_key is not null; unique (approval_id,
revision, user_id) where decision in (approve, edit) — one key per user per revision (§3.3).
Trigger refuses UPDATE/DELETE/TRUNCATE (as `ticket_events`, M3.5).

### 2.6 `app.approval_tokens` (minted tokens; readable ≤ 900 s, purged about a minute after expiry)
| Column | Type | Rule |
|---|---|---|
| approval_id | uuid FK | PK (approval_id, action_index) |
| action_index | int | index into `approved_actions` |
| jti | uuid UNIQUE | also in the event (not secret) for joining with `mcp.write_audit` |
| token | text NOT NULL | the compact JWT. No index, unique, check or foreign key on this column (R-4f: a unique violation's DETAIL `Key (x)=(val)` would echo it). **This alone is not enough (B-R2-2):** a NOT NULL or CHECK violation on ANY column of the row reports `DETAIL: Failing row contains (…)` with every value of the row, the token included; asyncpg puts DETAIL into the error text, SQLAlchemy carries it, `hide_parameters` does not remove it, and Postgres writes ERROR + DETAIL to its own log. Hence the four measures below |
| expires_at | timestamptz | = claim `exp` |
| created_at | timestamptz | |

Read path for the worker — **view `app.approval_tokens_ready`** (owner `app`, default security,
`WITH (security_barrier = true)`):
```sql
SELECT t.approval_id, t.action_index, t.token, t.expires_at
FROM app.approval_tokens t
JOIN app.approval_requests r ON r.id = t.approval_id
WHERE r.status = 'approved'
  AND t.expires_at > now()
  AND NOT EXISTS (SELECT 1 FROM app.approval_request_closures c WHERE c.approval_id = t.approval_id)
```
`app_worker` has SELECT on the view and no privilege on `approval_tokens` (PG2: the view reads the
base table as its owner). `security_barrier` (PG2: orders predicate evaluation) is required
because `app_worker` owns schema `lg_checkpoints` and could create a function there and call it in
a WHERE clause against the view; with the barrier the view's own filter runs first, so such a
function only ever sees approved, unexpired, unclosed rows.

**Purge.** The API deletes token rows whose `expires_at < now()` or whose request has a closure:
on every approvals request and in a lifespan task every 60 s. As built: tokens expire 900 s
after minting and the worker's only read path, the view `approval_tokens_ready`, filters
`expires_at > now()`; the row itself is purged within about a minute after expiry (the 60 s
purge task, or the next approvals request), longer while the api is down (both purge paths run
in the api). `app_api` holds INSERT and DELETE on the table and column SELECT on `(approval_id, action_index, jti, expires_at)` only (PG1; R-4b:
`DELETE … WHERE` needs SELECT on exactly the columns it reads, which these are); it never reads
`token`.

**Token rows never reach a constraint violation in a loggable form (B-R2-2):**
1. **Validated in code before the INSERT:** the complete row (approval_id, action_index in range,
   jti a UUID, token non-empty and of JWT shape, expires_at aware and in the future, created_at)
   is a Pydantic model validated before the statement is built; a failure raises `MintFailed`
   with field names only — raised `from None`; the Pydantic `ValidationError` is never logged,
   chained or returned, because its text includes `input_value` (the token itself). So a NOT NULL
   or CHECK violation cannot come from our data. T-SEC-7(e): a malformed token row (e.g. a token
   that is not JWT-shaped, or a naive `expires_at`) reaches the code check → 500 `mint_failed`;
   the API logs, the response and `__cause__`/`__context__` of the raised error contain no token.
2. **Exception handling:** the insert runs on the API engine created with `hide_parameters=True`
   (R-4f). Any exception of that transaction is caught in an `except` that does **not log it**,
   and replaced by `MintFailed("approval token rows could not be stored")` raised `from None`
   (no driver message, no parameters, no chained cause, `__context__` suppressed); HTTP 500
   `mint_failed`, nothing committed. The global exception handler never sees the original.
3. **Postgres's own log:** the compose `postgres` command pins `log_error_verbosity=terse` (no
   DETAIL in the server log) besides the statement-logging settings of §9.
4. **Tests:** T-SEC-7(b) forces a **NOT NULL violation** on the `approval_tokens` insert (test hook
   bypassing step 1, e.g. a NULL `expires_at`), a CHECK violation if the table has any, and a PK
   violation; it scans the API's captured logs, the HTTP response and the **Postgres container
   log** for the token. T-SEC-8 asserts `SHOW log_error_verbosity` = `terse` on the running
   database.

**Why this design (alternatives considered).**
| Option | Rejected because |
|---|---|
| Worker asks the API for a token at execution time (HTTP) | needs a worker → API credential and endpoint; a compromised worker can ask for any approved request just as it can read the view; mints later than "when the last key is given" (point 6) |
| Token in the arq resume job's arguments | the job payload sits in Valkey (and arq may keep it with the result); Valkey has no column-level access control; the API and worker share it |
| Token in the resume value / state | forbidden (ruling C; LG3: the resume value is stored in `checkpoint_writes`) |
| SECURITY DEFINER read-once function | unverified PG facts (default EXECUTE grants, search_path hardening; §11.2 U-1); read-once also turns a crash between read and call into a lost approval (crash table, §4.4) |
| **Chosen: owner view, security_barrier, filtered to approved ∧ unexpired ∧ unclosed; API cannot read the column; purge after expiry** | uses only verified facts (PG1, PG2); readable through the view for ≤ 900 s per token and only by the one worker role (the row is purged about a minute after expiry, longer while the api is down); the token is single-use, scope-bound and version-bound at commerce-mcp anyway (MCP1) |

### 2.7 SLA, outbox, escalation tables
| Table | Columns | Rule |
|---|---|---|
| `app.approval_sla_actions` | approval_id FK, kind (`remind` \| `reassign`), at; PK (approval_id, kind) | the PK makes each SLA step happen once across workers and restarts (§7) |
| `app.notifications` | id, recipient (`user:<uuid>` \| `pool:<role>`), kind (`approval_reminder`, `approval_reassigned`, `escalation`), approval_id NULL, ticket_id, created_at, read_at NULL | M7 console reads it; M5b only writes |
| `app.outbound_messages` | id, ticket_id, message_id (the inbound message replied to), kind (`holding_reply`), template_version, to_addr, status (`pending` \| `sending` \| `sent` \| `failed`), claimed_at, sent_at, created_at | partial UNIQUE (ticket_id) WHERE kind = 'holding_reply' → at most one holding reply per ticket, ever |
| `app.case_files` | id, ticket_id, message_id, reasons text[], payload jsonb (§6.3), created_at; UNIQUE (message_id) | written by `escalate` |
| `app.ticket_watchers` | ticket_id, watcher (`role:supervisor` \| `user:<uuid>`), reason, added_at; PK (ticket_id, watcher) | |
| `app.tickets` + `escalated_to text NULL` | CHECK in (`compliance`) | set by `escalate` |
| `app.messages` + `sweep_count int NOT NULL DEFAULT 0` | | sweeper (§8) |

### 2.8 Roles and exact grants (migration 0006; tables of 0006 and the existing ones)

`app` stays the owner (migrations, `scripts/users.py`, test setup). It is no longer a runtime
role: compose `api` connects as **`app_api`** (D9). The 0005 default privileges for `app_worker`
are revoked first (`ALTER DEFAULT PRIVILEGES FOR ROLE app IN SCHEMA app REVOKE SELECT, INSERT,
UPDATE ON TABLES FROM app_worker` and the sequences counterpart). R-4d: default privileges apply
only to objects created later by the named role, and a per-schema REVOKE removes only a per-schema
entry — 0005 created exactly such a per-schema entry for role `app`, so this REVOKE removes it;
T-ROLE-4 creates a scratch table as `app` after 0006 and asserts `app_worker` has no privilege on
it, and asserts `pg_default_acl` has no entry for `app_worker`. Every later table is closed by
default; 0006
then revokes all table-level privileges on its new tables from `app_worker` (PG1: a table-level
grant cannot be narrowed by a column REVOKE) and grants exactly the table below. plan §10's
sentence "a later migration revokes what a new table must not allow" becomes "every migration
grants explicitly; nothing is granted by default".

| Object | app_api | app_worker | mcp_app |
|---|---|---|---|
| schema `app` USAGE | yes | yes (0005) | yes (0003) |
| `tickets` | SELECT, INSERT, UPDATE(assignee_id, status, status_reason, updated_at) | SELECT, INSERT, UPDATE(every column the worker writes — status, status_reason, escalated_to, the classification and flag columns, updated_at; listed from the model in 0006) — **not** `assignee_id` (N-R2-2: the table-level UPDATE of 0005 is revoked first, PG1) | — |
| `messages` | SELECT, INSERT | unchanged (SELECT, INSERT, UPDATE) | — |
| `attachments` | SELECT | unchanged | — |
| `ticket_events` | SELECT, INSERT | unchanged (SELECT, INSERT) | — |
| `ticket_run_leases`, `graph_node_effects` | — | unchanged | — |
| `kb_documents`, `kb_chunks` | — | unchanged (SELECT) | — |
| view `ticket_photo_evidence` | — | — | SELECT (0003) |
| `users` | SELECT | SELECT(id, roles, active) | — |
| `personal_access_tokens` | SELECT | — | — |
| `approval_requests` | SELECT, UPDATE(status, revision, approved_actions, approvers_required, decided_at, requested_by_user_id, assigned_to) | SELECT, INSERT(the worker columns of §2.3 only), UPDATE(assigned_to) | — |
| `approval_request_closures` | SELECT | SELECT, INSERT(approval_id, status, reason) | — |
| view `approval_status` | SELECT | SELECT | — |
| `approval_decisions` | SELECT, INSERT | SELECT | — |
| `approval_tokens` | INSERT, DELETE, SELECT(approval_id, action_index, jti, expires_at) | — | — |
| view `approval_tokens_ready` | — | SELECT | — |
| `approval_sla_actions` | SELECT | SELECT, INSERT | — |
| `notifications` | SELECT, UPDATE(read_at) | SELECT, INSERT | — |
| `outbound_messages` | SELECT | SELECT, INSERT, UPDATE(status, claimed_at, sent_at) | — |
| `ticket_takeovers` (S5a, append-only) | SELECT, INSERT | SELECT | — |
| `pat_audit` (N10, append-only; `issued`/`revoked` by `scripts/users.py` as owner `app`, `expired_on_use` by the API) | SELECT, INSERT | — | — |
| `case_files`, `ticket_watchers` | SELECT | SELECT, INSERT | — |
| sequences `ticket_no_seq`, `ticket_events_id_seq` | USAGE, SELECT | unchanged | — |
| schema `lg_checkpoints` | none | owner | none |

(The exact `app_api` set on the existing tables is what the webhook and the approval routes need;
T-ROLE-2 runs the whole webhook and approval suites as `app_api`, so a missing grant fails a test,
and T-ROLE-1 pins the full list, so an extra grant fails too. R-4a: the webhook's and the
decision route's `SELECT … FOR UPDATE` need SELECT on the columns read plus UPDATE on one column,
which the column UPDATE grants give; R-4c: the cron's `INSERT … ON CONFLICT DO NOTHING` on
`approval_sla_actions` and `outbound_messages` needs SELECT on the conflict-target columns, which
the worker's table SELECT gives.)

**"The worker can neither mint nor approve", as grants and triggers:** `app_worker` has no INSERT
on `approval_decisions`; no INSERT on `approval_requests.status` / `revision` / `approved_actions`
/ `decided_at` / `requested_by_user_id` and no UPDATE of any of them (column grants, PG1), and
the insert and update guards (§2.3) refuse a row that is not a fresh `awaiting_approval` row; no
privilege on `approval_tokens` (only the filtered view); no access to `personal_access_tokens`;
the signing key is not mounted into the worker (§9). Static and DB tests: T-ROLE-1 (explicit
negatives: `has_column_privilege('app_worker', 'app.approval_requests', c, 'INSERT')` and
`'UPDATE'` false for c ∈ {status, revision, approved_actions, decided_at, requested_by_user_id,
approvers_required (UPDATE)}; `has_table_privilege('app_worker', 'app.approval_decisions',
'INSERT')` false; no privilege on `approval_tokens` or `personal_access_tokens`), T-ROLE-3 (as
`app_worker`: inserting a row with `status = 'approved'` is a privilege error; as `app` (owner):
the same insert is refused by the insert guard; every forbidden update of the guard list is
refused for each role), T-SEC-1…4.

---

## 3. Approval API (`apps/api`, prefix `/v1`)

### 3.1 Authentication (every route below)
`Authorization: Bearer hlpat_…`. A request without the header, with another scheme, a value not
matching `^hlpat_[A-Za-z0-9_-]{43}$`, an unknown digest, a revoked or expired token, or an
inactive user → **401** `{"error": "unauthenticated"}` (one code for all, no hint) before any other
check, any database read of the resource, or any body validation. The token and the header are
never logged, never echoed, never in an exception message (FastAPI validation errors are built
after auth). Roles come from `users.roles` at each request.

### 3.2 Endpoints
| Method | Path | Roles | Result |
|---|---|---|---|
| GET | `/approvals?status=awaiting_approval&role=` (replaces rest-api.md's `?status=pending&level=`; `role` = a missing key role; §12) | supervisor, finance, compliance | list: id, ticket_no, round, tier, approvers_required, keys given, assigned_to, due_at, effective status |
| GET | `/approvals/{id}` | supervisor, finance, compliance | approved/proposed actions (payload, amounts, entity, version shown = `approval_version`), verdicts with rule ids and policy version, revision, decisions so far (user id, role key, decision), effective status. No draft in M5b (M6) |
| POST | `/approvals/{id}/decision` | supervisor, finance | §3.3 |
| POST | `/tickets/{id}/takeover` | specialist, supervisor, finance, compliance, admin | §6.4 |

### 3.3 `POST /approvals/{id}/decision`
Body (Pydantic, `extra="forbid"`): `{decision: approve|edit|reject|takeover, revision: int,
edited_action?: {action_index: int, amount: {amount_minor: int, currency: str}}, reply_text?:
str | None = None, comment: str = ""}`. `reply_text` stays in the schema as rest-api.md lists it
(S14), so sending it is not a schema 422; a non-null value → 422 `edit_not_allowed` (reply text
is M6). Any other unknown field → 422 `validation_error` (after auth). One transaction; lock order everywhere (API decision, API takeover, worker `escalate`,
worker `request_approval`): the ticket row `FOR UPDATE` first, then the request row `FOR UPDATE`
(no deadlock between the API and these worker nodes; **not true for the SLA cron**, whose step locks
the request first: changelog v1.1.22, delta review; fixed in M7). Checks in this order, first failure wins:

| # | Check | Response |
|---|---|---|
| 1 | auth (§3.1) | 401 `unauthenticated` |
| 2 | the request exists AND the user ever requested or took over: the user is its `requested_by_user_id`, or appears in the append-only `app.ticket_takeovers` for the request's ticket (S5a: every taker, not only the latest; a second takeover does not free the first taker) — whatever the request's status and the user's roles | 403 `requester_cannot_approve` (the user already knows this request: no existence leak) |
| 3 | user holds `supervisor` or `finance` | 403 `role_not_permitted` (also for unknown ids: no existence leak) |
| 4 | request exists | 404 `not_found` |
| 5 | effective status = `awaiting_approval` | 409 `not_pending` (`status` in details) |
| 6 | body `revision` = current revision | 409 `stale_revision` (the approver must look again) |
| 7 | the ticket is agent-actionable: status ≠ `escalated`, `assignee_id` IS NULL, no ticket flag in {`sanctions_hit`, `bec_suspected`, `escalation_signal`} | 409 `ticket_not_actionable` (B3; FR-ESC-01, FR-ESC-02) — for every decision, reject included; the escalation or takeover already ended the agent's path (§6.3, §6.4) |
| 8 | approve/edit: the user holds a role in `approvers_required` whose key is still missing on this revision | 403 `no_missing_key_for_role`; if the user already gave a key on this revision: 403 `distinct_approvers_required` |
| 9 | edit: §3.4 | 422 (codes below) |
| 10 | reject/takeover: the user holds a role in `approvers_required` | 403 `no_missing_key_for_role` |

Check 2 precedes the role check so that 06 "Requester cannot approve their own request" is
refused for being the requester/taker (lee is a specialist; with the role check first the 403
would be `role_not_permitted` and the scenario would not test the rule). T-API-1 also covers a
supervisor who took over (403 `requester_cannot_approve`, not the role code).

Then: insert the decision row (one key per decision: when the user holds several missing roles the
key given is the first missing role in the order `finance`, `supervisor`; the other stays missing
for another person — "one user holding both roles counts once"); append event `approval.decided`
(actor `user:<uuid>`; payload `{approval_id, user_id, decision, role_key, revision, keys_given,
keys_missing}`; no comment text — the comment stays in the decision row); then:
- `reject` → status `rejected`, `decided_at`; event `approval.rejected` (actor `user:<uuid>`).
- `takeover` → status `taken_over`; ticket takeover as §6.4 (same transaction).
- approve/edit and a key still missing → status stays; 200 `{status: "awaiting_approval",
  keys_missing}`. (06 "only fei approves → the graph stays interrupted".)
- **Approvers recomputed (S11, defence in depth):** before counting keys, the API re-runs
  `policy.evaluate` on the stored `policy_facts` (with the current revision's amounts) and the
  ticket flags, applies the same gate function the worker uses — moved from `agent.risk` to
  `policy.gate.approvers_for(...)` in `packages/policy`, which both import (N-R2-3: `apps/api`
  never imports `packages/agent`; T-SEC-3's dependency check asserts it; `agent.risk` keeps
  re-exporting the moved gate names, so the M5a risk-gate property tests run unchanged — no
  earlier assertion changes) — and widens `approvers_required`
  to the union (the update guard allows only widening). A widened set records event
  `approval.approvers_widened` and leaves the new role's key missing. commerce-mcp stays the last
  line (`writes.py` approver coverage, step 6). T-API-5: a request row written with understated
  approvers → widened at decision time; with the recomputation disabled by a test hook, the
  minted token is refused by commerce-mcp (`approvers_not_covered`) and nothing is written.
- **Key givers re-checked at the last key (S10):** a key counts only if, at mint time, its giver
  is `active`, still holds the key's role, and the PAT recorded on the decision row (`pat_id`) is
  neither revoked nor expired; checked in the same transaction for every earlier key of the
  revision. A key that fails is not counted (event `approval.key_invalidated`
  `{approval_id, user_id, role_key, cause}`), status stays `awaiting_approval`, response lists
  `keys_missing`. T-API-6 deactivates, de-roles and revokes between the first and the last key.
- approve/edit and **no key missing** → mint (§3.5), insert token rows, status `approved`,
  `decided_at`, event `approval.approved` (actor `user:<uuid>` of the last key; payload
  `{approval_id, approver_ids, approver_roles, revision, jtis}`).
After commit, for `approved`, `rejected`, `taken_over`: enqueue the resume job (§4.3) with
`_job_id = f"resume:{approval_id}"`; an enqueue failure does not undo the decision: 200 with
`resume_enqueued: false`, logged (ids only); the sweeper re-enqueues (§8).

**Two distinct users (point 3).** Every key is given by a different user id: one user gives at
most one key per revision (unique index + check 8). This applies whenever `approvers_required`
has two roles — above USD 2,000 (two-key band) and also a `credit_hold` buyer between USD 200 and
2,000 (supervisor + finance, spec FR-HITL-04) — matching commerce-mcp's own rule "a verdict
needing N ≥ 2 roles needs N distinct approver ids" (mcp-tools.md step 6, G11).

**USD conversion (point 3).** The API never converts currency. "Above USD 2,000" is decided by the
policy engine: `approvers_required` comes from the gate on the verdict the worker computed with
`fx_to_usd` = `Decimal(get_fx_rate(order currency → USD).rate)` (plan §4.3 facts mapping; 1 for
USD). Spec A4 ("compare in USD at decision time") is enforced after the decision by `revalidate`,
which re-reads the rate and re-runs the policy (§5), and again by commerce-mcp's own
re-evaluation (mcp-tools.md step 5).

### 3.4 Edit (point 7; FR-HITL-03)
Allowed only on the `amount` of a money action (`issue_credit_note`, `issue_refund`). Rules:
| Check | Response |
|---|---|
| `action_index` in range and the action is a money tool | 422 `edit_not_allowed` |
| currency = the action's currency | 422 `edit_currency_mismatch` |
| `0 < amount_minor` | 422 `invalid_amount` |
| `amount_minor ≤` the amount of the ORIGINAL proposal (`actions[i]`, not the current revision) | **422 `edit_exceeds_proposed_amount`** |
| policy re-evaluation: `policy.evaluate(policy_id, policy_facts[i] with requested_amount := edited)` returns `auto_approve` or `needs_approval` | 422 `edit_rejected_by_policy` (details: decision, rule_ids) |

On success: `revision += 1`; `approved_actions` = the actions with the edited amount and a
recomputed `payload_hash = policy.actions.payload_hash(tool, buyer_id, args)` (same function as
commerce-mcp, agent decision 23); `idempotency_key`, `expected_version`, `approval_version`
unchanged; `approvers_required` := `approvers_required ∪ (approvers of the edited verdict ∩
{supervisor, finance})` — an edit never removes a key (an approver cannot edit an amount below
a band to drop the second key). The editor's decision row (decision `edit`, `role_key` per check
8) is the first key of the new revision; keys of the old revision no longer count. Events:
`approval.decided` with `decision: "edit"` and `{action_index, amount_from, amount_to}` (ids and
integers only). Reason-code and reply-text edits are not in M5b (§11.1 Q-9).

### 3.5 Minting (point 6) — `api.approvals.minting`, the only module that loads the private key
Loaded at API start from `APPROVAL_SIGNING_KEY_FILE` (Ed25519 PKCS8 PEM; the API refuses to start
when it is unset, unreadable, or not Ed25519). `kid = "hl-" + sha256(raw public key).hexdigest()[:16]`
(the rule of `scripts/approval_keys.py`, so it matches the JWKS commerce-mcp loads). One token per
action of `approved_actions` whose tier is R2 or R3 (R1 actions need none: mcp-tools.md step 6).
Header `{alg: "EdDSA", kid, typ: "JWT"}`. Claims (exactly the set MCP1 verifies):

| Claim | Value |
|---|---|
| iss / aud | `harborline-api` / `commerce-mcp` |
| iat, nbf | decision time (UTC seconds) |
| exp | iat + 900 (`exp − iat ≤ 900`, MCP1) |
| jti | uuid4 |
| apr_id | approval id |
| ticket_id | the request's ticket id (commerce-mcp compares with `_meta.ticket_id`) |
| action_type | the tool name |
| entity_type / entity_id | `sale.order` / SO number for order tools; `res.partner` / contact id for `update_contact` |
| amount_minor / currency | the (edited) amount for money tools; both null otherwise |
| idk | the action's `idempotency_key` |
| ver | the action's `approval_version` — the entity version recorded at proposal and shown by GET `/approvals/{id}` (the state the approver saw) |
| ph | the action's `payload_hash` in `approved_actions` (edited arguments) |
| approver_ids | user ids (strings) of the key decisions of the current revision, distinct |
| approver_roles | their role keys, ⊆ {supervisor, finance} |

The API refuses to mint (500 `mint_refused`, nothing committed) when a required role is outside
{supervisor, finance} or a claim would be empty. Tokens never leave the transaction except as
`approval_tokens` rows; they are not in the HTTP response.

---

## 4. Graph

### 4.1 Threads (D1 — changes the plan §4.1 rule "thread_id = ticket_id")
**Problem.** Today a ticket's thread is pending until its message is processed, and a fresh run of
any other message of the ticket raises `ThreadBusy` (deferred 30 s, at most 20 tries). A run
parked at `await_approval` waits hours (SLA 4/8 business hours, longer over a weekend): every
later message of the ticket would be deferred until it fails, against owner note 1 of M5.1 ("no
inbound buyer message may end without an effect…") and NFR-01. And a fresh run with new input on
a thread that holds a pending interrupt is not a resume: the interrupting node re-runs and raises
a NEW interrupt with a new id (R-1), so the parked approval would be stranded behind an interrupt
nobody resumes.

**Decision D1.** One LangGraph thread per message run: `thread_id = f"{ticket_id}:{message_id}"`.
Every fresh run already resets every per-run field (`initial_state`), so no state crosses runs
today. The ticket lease (ruling B) still serialises runs of one ticket. Ordering is kept by a DB
rule replacing `ThreadBusy`: a fresh run of message M is deferred (`Retry`, 30 s) while another
message of the same ticket has a started run — **a checkpoint exists for that message's thread**
(`checkpointer.aget_tuple(config)` is not None; S2: not "≥ 1 `graph_node_effects` row", which
misses a run that crashed before its first effect) — `processed_at IS NULL`, and is not parked (no
request in `awaiting_approval` / `approved` without closure for that message). Legacy: a message whose legacy thread (`thread_id = ticket_id`) names it and is unfinished
is resumed on that thread (no legacy thread can hold an interrupt: no approvals existed before
M5b). GRAPH_VERSION `1.1 → 1.2` (MINOR: nodes and fields added, old checkpoints resumable).
**A legacy 1.1 run resumed under 1.2** (S2): the state's `graph_version` (set by `initial_state`)
is `1.1`; `route_after_risk_gate` routes such a run by the M5a rule (`human_review` on a review
reason, else `update_ticket`) — its stored `risk_gate` effect never enters `request_approval`,
`execute_actions` or `escalate`; T-RES-9 resumes a 1.1 checkpoint with a stored `risk_gate`
effect holding proposals and asserts no request and no write. M5a tests whose thread rule
changes: `tests/integration/test_durable_run_pg.py` (asserts `thread_id == ticket_id`, l.235, and
the module docstring), the `ThreadBusy` behaviour in `apps/worker/src/worker/main.py` and its
tests in the worker suite (replaced by the ordering rule, T-RES-6); `test_checkpoint_storage_pg.py`
uses its own marker thread ids and is unaffected; `agent.pipeline` docstring.

**Later runs on a ticket with a parked request (S12).** Status precedence while the ticket has a
request in `awaiting_approval` or `approved`-unclosed: another message's `update_ticket` and
`human_review` (M2/M5a nodes) do not move the status off `awaiting_approval` (they still apply
classification and events; `human_review` adds the ticket flag `review_requested` and its event
instead of the status change); `escalate` overrides it (status `escalated`, the parked request
becomes undecidable, §6.3). The resumed run never relies on a status it saw before parking: every
node after `await_approval` re-reads the ticket under its row lock and walks the allowed edges
from the current status; the final node of the resumed run sets its own outcome status only when
no other request of the ticket is still pending (else it keeps `awaiting_approval` and adds its
review flag). T-RES-10 covers: a second message ending in `human_review` while the first is
parked; then approve; and the reverse.
Consequence recorded for the owner (§11.0 C-1): no state crosses runs through the checkpointer; the
M6 `thread_summary` (plan §4.2) must be built from the database (messages, events), not from the
thread's earlier state.

### 4.2 Nodes and edges (all new names listed for plan §4.6; none renamed or removed)
```
identify_sender ──sanctions screen hit (§6.2, any non-automatic message)──▶ escalate
plan_subtasks ──any subtask of tier R4──▶ escalate ──▶ update_ticket
plan_subtasks ──▶ run_sop (per subtask) ──▶ risk_gate                    (also on an SOP review reason, D4)
risk_gate ── any escalate ─────────────────────────────▶ escalate
risk_gate ── any block / SOP reason / invalid_proposal / ticket not agent-actionable / pending duplicate ─▶ human_review
risk_gate ── nothing proposed ─────────────────────────▶ update_ticket
risk_gate ── every action auto AND tier R1 ────────────▶ execute_actions
risk_gate ── otherwise (some approval, or auto R2/R3) ─▶ request_approval ──▶ await_approval (interrupt)
await_approval ── approved ──▶ revalidate
await_approval ── rejected ──▶ human_review (approval_rejected)
await_approval ── taken_over ─▶ human_review (taken_over; status kept, §6.4)
revalidate ── ticket not actionable (check f) ▶ human_review (agent_not_actionable)
revalidate ── unchanged ─────────────────────▶ execute_actions
revalidate ── changed, still approvable ─────▶ risk_gate (round + 1)
revalidate ── changed, reject/needs_info ────▶ human_review (action_blocked)
revalidate ── changed, escalate ─────────────▶ escalate
execute_actions ── next action ──────────────▶ execute_actions
execute_actions ── all ok, follow-up (§4.7) ─▶ revalidate (rebuild mode; it increments the round, §4.6)
execute_actions ── all ok ───────────────────▶ human_review (reply_required; M6 replaces with draft_reply)
execute_actions ── conflict / token expired / token spent ─▶ revalidate (rebuild mode)
execute_actions ── refused / unconfirmed ────▶ human_review (execution_refused | execution_unconfirmed)
any route with round > 2 ────────────────────▶ human_review (approval_rounds_exceeded)
```
New public node names: `request_approval`, `await_approval`, `revalidate`, `execute_actions`,
`escalate`. New review reasons: `approval_rejected`, `taken_over`, `reply_required`,
`execution_refused`, `execution_unconfirmed`, `approval_rounds_exceeded`, `approval_pending`
(duplicate, below), `agent_not_actionable`. New state fields (per run, reset by `initial_state`):
`approval_round` (int, §4.6), `revalidate_mode` (`check` | `rebuild` | None), `approval_id`
(str | None), `approval_outcome` (str | None), `sanctions_screen` (dict | None, §6.2),
`executed_actions` (list of `{round, action_index, action_type, entity_id, idempotency_key,
outcome, result_ids}`), `escalation` (dict | None). No field ever holds a token.

**Risk-gate routing rules (deterministic, in this order):**
1. Any action outcome `escalate`, or a run flag `sanctions_hit` → `escalate`.
2. **D4 (decision 40):** the run has an SOP review reason (incl. `invalid_proposal`) or any
   outcome `block` → `human_review` with the most severe reason (`escalation_required` >
   `action_blocked` > the SOP reason > `action_proposed`); nothing executes and no approval is
   requested. `run_sop`'s review reasons now route to `risk_gate` (not directly to
   `human_review`) whenever at least one action was proposed by any subtask, so every valid
   proposal is gated and gets its `risk_gate.decided` event; without proposals the M5a route is
   kept. All-or-nothing per run: a partially valid run executes nothing. **N11:** `run_sop` does not
   continue to later subtasks after a review reason (M5a behaviour kept: continuing would add
   model calls and change the cassettes, D-NOMODEL); the proposals of the subtasks already run are
   gated, and the subtasks not run are listed in the `human_review` event (`skipped_subtasks`).
3. The ticket is not agent-actionable — status `escalated`, taken over (`assignee_id` set), or a
   ticket flag in {`sanctions_hit`, `bec_suspected`, `escalation_signal`} (one predicate,
   `common.tickets.agent_actionable` in `packages/common` — not `packages/agent`, so `apps/api`
   does not import LangGraph (N-R2-3) — used here, in `revalidate` check (f) and — the same SQL — in
   the API's check 7) — → `human_review` reason `agent_not_actionable` (FR-ESC-02: after takeover
   the agent does not act; the human sees the proposals as events). The status stays.
4. A request in `awaiting_approval` or `approved`-unclosed exists on the ticket for the same
   (action_type, entity_id) → `human_review` reason `approval_pending` (no duplicate approval for
   the same entity from a second message).
5. Nothing proposed → `update_ticket`.
6. Every action `auto` and tier R1 → `execute_actions` directly (R1 needs no token, mcp-tools.md
   step 6). An `auto` outcome on R2/R3 still goes through approval: the worker never sends an
   R2/R3 write without a token (§10).
7. Otherwise → `request_approval` with all actions of the run in one round (one request; one
   token per R2/R3 action; approvers = union of the per-action gate approvers ∩ {supervisor,
   finance}; a `compliance` approver never reaches here — it is `escalate`).

### 4.3 Interrupt placement and resume (exactly-once, LG1–LG6)
- **`request_approval`** (recorded effect, seq = round, one fenced transaction): insert the
  `approval_requests` row (deterministic id, §2.3), `assigned_to` (§7.2); apply the run's accepted
  classification through the same function `update_ticket` uses (`_apply_classification`) and
  mark `classification_applied` in the update so the final `update_ticket` does not apply it
  twice; ticket status along allowed edges (`new|reopened → triaged → in_progress →
  awaiting_approval`, `triaged|awaiting_customer → in_progress → awaiting_approval`,
  `in_progress → awaiting_approval`; `human_review` keeps its status), each with
  `ticket.status_changed`; event `approval.requested` (actor `system`; `{approval_id, message_id,
  round, action_types, entity_ids, idempotency_keys, approvers_required, tier, due_at}`).
  A message that may not change the ticket never reaches here (its sender is not a verified
  contact of the ticket's buyer → the gate blocks, `agent.risk` rule 4).
- **`await_approval`** (no DB write, no recorded effect): its only statement before
  `interrupt()` reads `state["approval_id"]` (pure; LG1). `interrupt({"approval_id": id})` — the
  interrupt value and the resume value carry the approval id only (ruling C; LG3). After resume:
  the resume value must equal `state["approval_id"]` (else `RuntimeError`, fail closed, no write);
  one short read transaction reads the effective status; `approved` / `rejected` / `taken_over`
  → `approval_outcome`; any other status raises `ApprovalNotDecided(approval_id)` (ids only; R-3
  stores `repr(exc)` in `checkpoint_writes`; never happens: the resume job only resumes a decided
  request, and a stored RESUME value wins on the next resume, R-2). The `durable` wrapper finds no effect for this node and runs it, so on resume
  `interrupt()` returns the resume value (LG1); the lease renewal before it is idempotent.
- **Resume job** `resume_approval(ctx, approval_id)` (worker; registered in `WorkerSettings`,
  `max_tries` 20 like the inbound job):
  1. Read the request (effective status, ticket, message). `awaiting_approval` → `"not_decided"`
     (no-op). A closure exists → `"closed"` (no-op).
  2. Take the ticket lease for that message (`Retry` while another run holds it).
  3. `snapshot = await graph.aget_state(config)` on the message's thread; find the
     `Interrupt` in `snapshot.tasks[*].interrupts` whose `.value["approval_id"]` equals the id
     (LG4). Found → `ainvoke(Command(resume={interrupt.id: approval_id}), config,
     durability="sync")` (LG6: dict keyed by interrupt id). This is idempotent (R-2): after a crash
     that followed a stored RESUME the answered interrupt is still listed, the same command re-runs
     `await_approval` once and the STORED value wins; once the task finished, a further resume with
     that id is a no-op. **Branch order when it is not found (S-R2-4), first match wins:**
     (i) **an interrupt for ANOTHER approval id is pending** on the thread (a later round parked)
     → `"superseded"`, a no-op: never `ainvoke(None)` (it would re-raise that other interrupt,
     R-1, and could look like a resume); (ii) the message is processed → `"already_resumed"`;
     (iii) unprocessed and no interrupt pending (the run passed `await_approval` and a LATER node
     crashed) → `ainvoke(None, …)`: a normal pending resume; recorded effects answer replayed
     nodes.
  4. If the run ended (END reached) → `processed_at` set fenced (as `_run`); if it parked again
     (new round) → no `processed_at`; release the lease. **If it parked again on a request that
     is already decided** (the inbound job died between the `request_approval` commit and the
     interrupt checkpoint, and the decision's resume found no interrupt), the job resumes it
     at once in the same lease (one more pass of step 3) instead of waiting for the sweeper.
  5. **`processed_at` (N9):** today `_run` sets it unconditionally after `ainvoke`; M5b changes
     `_run` (inbound and resume paths) to set it only when the graph reached END
     (`aget_state(config).next == ()`); a parked run leaves it NULL. T-RES-5 asserts both.
  6. **arq result keys (S13):** `forget_inbound_result` (`after_job_end`, worker/main.py) deletes
     only `inbound:` results; it is extended to the `resume:` prefix, so a re-enqueue of
     `resume:<id>` after any finished resume job is not a silent no-op for the result's lifetime
     (ARQ2). T-SWP-3 asserts the re-enqueue after a finished resume job runs.
- **Inbound job on a parked message** (`process_inbound_message`): before invoking, a message
  with a request in `awaiting_approval` → returns `"awaiting_approval"` (no `ainvoke`: with
  `None` it would only re-raise the same interrupt, R-1, and cost a lease); a request decided but
  not closed → enqueues `resume:<id>` and returns `"resume_enqueued"`.
- **After `ainvoke` returns parked**, the job checks with `aget_state` that the interrupt for the
  new approval id is persisted before returning (LG5 is not documented); a missing interrupt
  raises (the message stays unprocessed and is retried; the deterministic request id makes the
  retry idempotent). Tested on Postgres (T-RES-3).
- **What the API does:** only DB writes and `enqueue_job("resume_approval", approval_id,
  _job_id=f"resume:{approval_id}")`. The API has no checkpoint access (ruling C) and needs none.

### 4.4 `execute_actions` — exactly once per action
One action per superstep (as `sop_call_tool`): the node runs once per action of
`approved_actions` (or of the R1 auto set), in proposal order, and loops on itself. Recorded
effect per action: node `execute_actions`, seq = `round × 100 + action_index`. Steps for action i:
1. `durable`: a recorded effect for (message, `execute_actions`, seq) → returned; nothing is
   called (C5).
2. Defence in depth before any call: the action in `approved_actions` has the same
   `action_type`, entity, `idempotency_key`, `expected_version` as `actions[i]` and an amount ≤
   the original, and the ticket is still agent-actionable (§4.2 rule 3 predicate); else outcome
   `refused_locally` → closure `voided` (`execution_refused` or `ticket_not_actionable`) only when
   the action belongs to a request (R2/R3 or an approved R1); on the R1-auto path (no request) no
   closure, the effect records `refused_locally` (B-R2-1) →
   `human_review`.
3. R2/R3: read the token in a short read transaction from `approval_tokens_ready` (kept in a local
   variable only). Missing (expired or purged) → call without a token (commerce-mcp answers a
   completed or landed key from its idempotency row before the token step, mcp-tools.md step 2).
4. Call through `McpToolCaller.write(...)` (new method in `agent.tools.mcp_caller`, the only
   `_meta` builder; reachable only from this node, static test T-SEC-6): arguments = the approved
   payload + `idempotency_key` + `expected_version` + `approval_token`; worker timeout 10 s.
   Transient outcomes (`Unavailable`, timeout, transport error, `details.code` ∈ {`in_progress`,
   `busy`} — `busy` is commerce-mcp's retryable lock-wait `Conflict`, `store.py` "busy"; S-R2-1)
   are retried inside the node with the same key and token, waits 2, 4, 8, 16, 16 s
   (`GraphDeps.sleep`, `keep_lease` before each), i.e. past commerce-mcp's 30 s pending window.
   **Token-free failure path (B4; R-3: a failed task's `repr(exc)` is stored in
   `checkpoint_writes`).** Steps 3–4 run inside one `try`; any exception that is not one of the
   caller's typed results (driver error, HTTP library error, serialisation error, cancellation
   excepted) is replaced by `WriteCallFailed(action_type, idempotency_key, error_type=<class name>)`
   raised `from None`: its args hold no token, no payload, no exception message of a library (a
   message could quote a request), and `__cause__`/`__context__` are suppressed; the token variable
   is deleted in `finally`. The caller's own typed errors carry only commerce-mcp's error type,
   `details.code` and ids (commerce-mcp never echoes a token, mcp-tools.md). The HTTP client never
   logs request bodies or headers (static check: no httpx/httpcore logger and no `mcp` client library logger (N-R2-6) at DEBUG in the worker
   logging config; T-SEC-4 failure path).
5. Outcome, classified on commerce-mcp's **typed `details.code`** (S4: never on the message
   text; commerce-mcp gains the codes in M5.4c, mcp-tools.md edit in §12) → one fenced effect
   transaction (effect + events + closure when it is the last action):

| MCP outcome (`error.type` / `details.code`) | Recorded outcome | Event | Closure | Next |
|---|---|---|---|---|
| ok (fresh or replayed result) | `ok` + result ids (`claim_id`, `credit_note_id`, `refund_id`, …) | `action.executed` | `consumed` if last | next action / follow-up / `reply_required` |
| `Conflict` / `version_conflict` (`details.current_version`) | `conflict` | `action.execution_failed` | `voided` (`execution_conflict`) | `revalidate` rebuild, round + 1 |
| `Unauthorized` / `token_expired` or `token_required` | `token_expired` | `action.execution_failed` | `expired` | `revalidate` rebuild, round + 1 |
| `Unauthorized` / `token_already_used` | `token_spent` (not landed: a landed key is answered at step 2 before the token) | `action.execution_failed` | `voided` (`token_spent`) | `revalidate` rebuild, round + 1 |
| `Unauthorized` / `token_invalid`, `token_lifetime`, `scope_mismatch`, `approvers_not_covered`, `distinct_approvers`; `PolicyRejected`; `ValidationError` (incl. `idempotency_key_reuse`); `NotFound`; an unknown or missing code | `refused` (+ type, code, MCP decision/rule ids when present) | `action.execution_failed` | `voided` (`execution_refused`) | `human_review` `execution_refused` |
| still transient after the retries | `unconfirmed` | `action.execution_unconfirmed` + ticket flag `write_unconfirmed` | `voided` (`execution_unconfirmed`) | `human_review` `execution_unconfirmed` (a human re-checks; a later call with the same key returns the truth from the ERP ledger) |

An unknown or missing `details.code` is `refused` (fail closed), never a new round.
**As built (M5.4c, changelog v1.1.19 decision 50):** the "Event" column is not what the code
writes: every outcome, failures included, writes one `action.executed` whose payload carries the
outcome (`ok`, `conflict`, `expired`, `token_spent`, `refused`, `unconfirmed`,
`refused_locally`), `error_type` and `code`; there is no `action.execution_failed` or
`action.execution_unconfirmed` event.

Event payloads hold ids, codes, integers and hashes only: `{approval_id, round, action_index,
action_type, entity_id, idempotency_key, jti, outcome, error_type, result_ids}` — never the token,
the payload text or the email.

**Residual double-apply window (N2).** The argument below relies on commerce-mcp's 30 s pending
window: after 30 s a `pending` row whose ERP write did not land is treated as not landed. If an
ERP commit lands after that window (a stalled ERP call) and the worker meanwhile opened a new
round with a new key, the same business action could land twice. Mitigations: (1) a new round
always passes `revalidate`, which re-reads the entity; a landed write has bumped the order
version, so the new round's `expected_version` is the post-write version and the fresh facts
(cumulative credits, refunded) include the landed amount, so the policy proposes at most the
remainder; (2) commerce-mcp re-checks `expected_version` under its lock (step 4), so a write
prepared before the late landing is refused; (3) the policy invariants (cumulative credits ≤
paid, refund ≤ overpaid) bound the total. Residual: a late landing between revalidate's read and
the new round's write — then the version check (2) refuses it. Recorded, not eliminated.

**Rounds never double-apply.** A new round is opened only after a void/expiry whose cause proves
the round's write for that action did not land (revalidate before any call; `Conflict` at
commerce-mcp step 4 writes nothing; "token already used" is reported only for a key that has no
completed or landed row; an expired token is reported only after step 2 found no completed row).
Actions of earlier rounds that executed `ok` in this message run are never proposed again (the
rebuild excludes every `(action_type, entity_id)` in `executed_actions` with outcome `ok`). Keys of
round r ≥ 1 are `sha256(json([ticket, message, ordinal, action_type, entity_id, r]))`; round 0
keeps the M5a formula (agent-state: the key is fixed at proposal and kept through approval, edits
and retries of that round), so a definitive `failed` row of round r (another payload) never makes
round r + 1 an `idempotency_key_reuse`.

**Crash-point table** (one R3 action with token; R1 is the same without the token column):

| # | Worker dies… | State left | On resume (same message, new lease) | Effect on ERP |
|---|---|---|---|---|
| C0 | before reading the token | nothing new | node re-runs, reads token, calls | once |
| C1 | after reading, before the MCP call | nothing new | re-reads the token from the view (still valid), calls | once |
| C2 | after commerce-mcp `begin_write` committed, before the ERP call | mcp row `pending`, jti burned | same key + token: < 30 s → `Conflict` "in progress" (retried in node); ≥ 30 s → ledger empty → step 6 "token already used" → `token_spent` → void → round + 1 (re-approval) | none; never silently re-armed (mcp-tools.md "Cross-system atomicity") |
| C3 | after the ERP write landed, before `complete_write` | mcp row `pending`, ERP ledger row | step 2: ledger found → completed, result returned → `ok` | once |
| C4 | after commerce-mcp returned ok, before the effect commit | mcp row `completed` | step 2: completed, same hash → stored result (also with an expired or purged token: step 2 precedes step 6) → `ok` | once |
| C5 | after the effect commit, before the checkpoint | effect row | `durable` returns the recorded effect; no call | once |
| C6 | during the last action's effect transaction | rolled back as a whole (effect, events, closure `consumed` commit together) | as C4 | once |
| C7 | while parked at `await_approval` | checkpoint with interrupt; request awaiting | resume job after the decision (§4.3) | — |
| C8 | after resume, inside `revalidate` (reads only) | no effect | `revalidate` re-runs its reads; its effect (void / unchanged) is written once | — |

### 4.5 `revalidate` (point 7; FR-HITL-05) — §5

### 4.6 Rounds (B1)
`approval_round` starts at 0 (`initial_state`). **It is incremented in exactly one place: the
recorded effect of `revalidate`, and only when that effect emits new proposals** (outcomes
`changed, still approvable` in check mode and every rebuild outcome that proposes something). The
increment is part of the stored update, so a replayed `revalidate` returns the same round; no
other node writes the field. `risk_gate`, `request_approval` and `execute_actions` read it.
At most 3 rounds per message run (0, 1, 2): a `revalidate` whose increment would give 3 writes no
proposals, appends `approval.rounds_exceeded` and routes to `human_review` reason
`approval_rounds_exceeded`.

**Effect seqs (unique per message; the mode is encoded):**
| Node | seq | Notes |
|---|---|---|
| `risk_gate` | round | round 0 = the M5a seq 0 (unchanged) |
| `request_approval` | round | |
| `revalidate` check mode (after `approved` of round r) | r × 10 + 0 | |
| `revalidate` rebuild mode (after execution of round r: follow-up, conflict, token expired/spent) | r × 10 + 1 | |
| `execute_actions` | round × 100 + action_index | action_index < 100 (an approval with ≥ 100 actions is refused at `request_approval`) |
| `escalate` | 0 | once per message |
`revalidate` reads `mode` from the state field `revalidate_mode` (`check` \| `rebuild`) set by the
node that routes to it (`await_approval` sets `check`; `execute_actions` sets `rebuild` in the
same update that records its outcome), so the seq of a replay is computed from the checkpointed
state, before the node body runs (`durable` reads the effect first).

**Follow-up path, all nodes in order (D-CLAIM-1, at L0):** round 0 `risk_gate`(0) →
`request_approval`(0) → `await_approval` → `revalidate` check (0) → `execute_actions`(0:
`create_claim`) → `revalidate` rebuild (1, round := 1, proposes the money action with
`claim_id`) → `risk_gate`(1) → `request_approval`(1) → `await_approval` → `revalidate` check
(10) → `execute_actions`(100) → `human_review` (`reply_required`). T-RES-7 runs this path and
crashes once after each recorded effect and once inside each node before its effect; every replay
must end with one claim, one credit note, two requests (ids `uuid5(…:0)`, `uuid5(…:1)`), each
event once, and the same `approval_round` sequence.

### 4.7 Proposal fixes the bound scenarios need (M5.4e; recorded as agent decisions)
- **D-CLAIM-1 (money action needs its claim).** Today `sop_propose` proposes `create_claim` and the
  money action with `claim_id: null` (M5.2b; "resolving it at execution is an M5b design item").
  commerce-mcp evaluates a money action without `claim_id` as `overpayment` (mcp-tools.md step 5),
  so executing it would pay out under the wrong rules. M5b: for claim types other than
  `overpayment`, the money action is proposed only when the order has a claim of that type
  (`get_claims`), with its `claim_id`; otherwise only `create_claim` is proposed and marked
  `follow_up: money`. After `create_claim` executes ok, `execute_actions` routes to `revalidate`
  in rebuild mode (round + 1): fresh facts now include the claim, so the money action is proposed
  with `claim_id` and the current order version and goes through `risk_gate` → approval. Consequence
  at L0 (and at L3 while agent decision 1 stands): a new claim needs two approvals in sequence
  (§11.0 C-2).
- **D-OVERPAY (REF-01 overpayment facts; agent decision 25 deferred them).** "Large refunds need two
  keys" needs an overpayment refund proposal. Facts from typed tool results only: `get_order`
  (`totals`, `paid`, `refunded`, `status`) and `get_invoice` (CI amounts): `overpaid = max(0, paid −
  max(total, Σ CI amounts) − refunded)` in the order currency — the formula commerce-mcp applies
  (mcp-tools.md step 5; `commerce_mcp.writes._overpaid`). **N4:** the formula moves to one pure
  function `policy.money.overpaid(order, invoices)` in `packages/policy` (both sides already
  depend on it, `policy/actions.py` header); commerce-mcp's `_overpaid` calls it, so the two
  cannot drift; T-OVP-1 runs on that one function plus a commerce-mcp regression test for an order that is not `CANCELLED`; a cancelled order → `needs_info`
  (`ask_for [order]`, the settlement path stays human). **`get_invoice` is read by code, not by
  the model (S7):** `sop_decide` (and `revalidate`) call `get_invoice(so_no)` through
  `McpToolCaller` directly, after gather, **before** the node's effect transaction and with a
  lease renewal before the call (M5a rule: no transaction is held across a tool call; N-R2-7), when the SOP is REF-01 and the claim type is
  `overpayment`; the SOP registry's `read_tools`, required facts and SOP version are unchanged, so
  no text that enters a model request changes (D-NOMODEL, §4.9). `claim_type` `overpayment` →
  `issue_refund` (buyer asked "refund") else `issue_credit_note`, no `claim_id`, `reason_code`
  `overpayment`, `amount` = the verdict's `computed.eligible_amount` (the ERP overpaid amount; a
  buyer-stated amount that differs is logged only, decision 22; the approver may edit down).
- **D-SANCTIONS** (§6.2).

### 4.8 Autonomy source
`GraphDeps.autonomy_for(intent) -> Autonomy` (default: the SOP registry's `default_autonomy`);
`risk_gate` reads it instead of `spec.default_autonomy`. M7.3 binds it to the settings table. The
06 Background step sets an override for `damage_claim` in the test deps.
**As built (M5.4f, changelog v1.1.19, pending owner review):** built as designed.
`risk_gate.decide(action, state, *, autonomy_for=None)` asks `autonomy_for` for the intent of the
action's SOP (`sop_results[sop_ordinal]["intent"]`); None → the registry default. A level outside
L0..L3 or a lookup that raises fails closed at L0 (never `auto`). The worker passes
`autonomy_for=None` until M7.3. Even at L3 no `auto_approve` verdict is reachable in the worker
today: `auto_approved_last_30d` is the fail-closed total (`agent.sop.facts`), so the claims policy
answers `needs_approval` (M6 gate note).

### 4.9 D-NOMODEL and the SOP-eval re-replay (S7)
M5b changes no prompt, no model request text, no tool schema shown to a model, and no SOP
registry field that enters a model request (`read_tools`, required facts, SOP text and version
stay as at 529e2cd). Every M5b fact is read by code (D-OVERPAY, D-SANCTIONS, revalidate). So the
committed cassettes still match request-for-request. **T-EVAL-1:** `make check` replays the SOP
eval (M5a split, committed cassettes) on the M5b graph and asserts 0 cassette misses; a miss is a
test failure (it means a model request changed). The replay's per-case results are then diffed
against the committed M5a result file and every difference is listed in the M5.4e commit message
and in `evals/reports/` (expected differences: review reasons now set by D4 — e.g. a case that
ended `invalid_proposal` with a valid sibling proposal now ends in `risk_gate` with the most
severe reason; cases that now reach `request_approval` and park; the overpayment case of REF-01).
A score below the 16/20 gate is committed as measured and recorded "not met, as measured" with a
follow-up task (owner rule 2026-12-20); it does not stop M5b.

---

## 5. Revalidation on fresh ERP facts (point 7)

`revalidate` (recorded effect, seq = round × 10 + mode, mode 0 = check, 1 = rebuild; the round
increment lives here, §4.6). Mode **check** (after `approved`) or **rebuild** (after a follow-up
or a void). No model call (M5b is deterministic): the SOP's buyer facts
(`sop_results[ordinal].facts`, statements the buyer made) are reused; only ERP facts are re-read.
0. **Check (f) first — ticket actionable (B3).** In one read transaction: the ticket status is not
   `escalated`, `assignee_id` IS NULL, and no flag in {`sanctions_hit`, `bec_suspected`,
   `escalation_signal`} (the predicate of §4.2 rule 3). Fails → `human_review` reason
   `agent_not_actionable`; no ERP read, no new round, both modes. **Closure only in check mode
   (B-R2-1):** in check mode the round's request is `approved` and unclosed, so the effect
   transaction writes closure `voided` (`ticket_not_actionable`) and event `approval.voided`. In
   rebuild mode the round's request already has its closure (`consumed` on the follow-up path,
   `voided`/`expired` written by `execute_actions`), and on the R1-auto path there is no request
   at all: `revalidate` then writes no closure (a second one would violate the closures PK and
   fail the effect transaction on every retry) and records only its effect and the event
   `agent.not_actionable` (actor `system`) `{message_id, round, mode}`. This closes the race in
   which an escalation or takeover lands after the approval and before execution. The API check 7
   (§3.3) closes the other order (escalation first, then a decision). T-REV-6 covers both orders
   and the third (escalation committed between `revalidate`'s effect and `execute_actions`:
   `execute_actions` re-checks the same predicate in its step 2 and records `refused_locally`
   with `ticket_not_actionable`).
1. Re-read **per action type, as the table of §5.1** (S6), code-built calls through
   `McpToolCaller` (never model-proposed; allowlist = the SOP's `read_tools` plus the code-only
   reads of §4.7): for order actions `get_order(ref=so_no)`, `get_buyer_profile()`,
   `get_fx_rate(from=order currency, to=USD)` (no `date`, decision 24), and per policy
   `get_claims(so_no)`, `get_shipment_tracking(so_no)`, `get_invoice(so_no)`. Reads may repeat after a crash (C8); the
   node renews the lease between calls. `Unavailable` (after the caller's own retries) → in check
   mode closure `voided` reason `erp_unavailable` and event `approval.voided` in the same effect
   transaction; in rebuild mode and on the R1-auto path no closure (same rule as step 0); then
   `human_review` `erp_unavailable` (S3). Without the closure the request would stay
   `approved` and unclosed for ever: §4.2 rule 4 (`approval_pending`) would block every later
   proposal on that entity and D1 would count the message as parked. A human re-raises the
   request (M7) or a later message starts a new one.
2. Rebuild the policy facts with the same pure functions as `sop_decide` (`agent.sop.facts`), run
   `policy.evaluate`, rebuild the actions with `sop_propose`'s pure builder (round key, §4.4),
   excluding executed ones.
3. **Check mode — "unchanged"** iff, for every action of `approved_actions`:
   (a) the fresh entity version equals the action's `approval_version` (equality only; versions are
   opaque); (b) the fresh rebuilt action has the same `action_type`, entity, payload except the
   amount; (c) `policy.evaluate` on the fresh facts with `requested_amount :=` the approved
   (possibly edited) amount gives `auto_approve` or `needs_approval`; (d) its approvers ∪ the
   run's flag approvers ⊆ the approved role keys; (e) the approved amount ≤ the fresh
   `computed.eligible_amount`. Unchanged → `execute_actions`. Event `approval.revalidated`
   `{approval_id, round, outcome: "unchanged", versions, policy_id, policy_version, rule_ids}` (S16;
`approval.voided` carries the same policy fields of the fresh evaluation; policy-less actions
carry `policy_id: null`).
   Checks (c) and (e) apply only to actions that carry a policy verdict; for a policy-less
   action (§5.1) check (c) is skipped and (d) uses the default approver set `{supervisor}`.
4. Otherwise: closure `voided` with the first failing reason in the order `version_changed`,
   `policy_rejects`, `verdict_changed`, `approvers_changed`, `amount_above_eligible`; event
   `approval.voided` (actor `system`; ids, reason, fresh decision and rule ids, fresh version);
   then the fresh proposals go to `risk_gate` (the effect sets round + 1, §4.6): `reject` / `needs_info` → block →
   `human_review` `action_blocked`; `escalate` → `escalate`; approvable → `request_approval` (a
   new request the approver re-approves). 06 "Stale state is revalidated before executing": the
   EUR 17,500 credit note moved the order to version 8 → `version_changed`; the fresh verdict is
   `reject` (cumulative credits would exceed paid) → no credit note issued, `human_review`
   `action_blocked`.
5. **commerce-mcp is the second line**: even if revalidation passed, commerce-mcp re-reads the
   version under its lock (step 4, `Conflict`), re-evaluates the policy on its own facts
   (step 5), and checks the token's `ver` and `ph` (step 6). A difference there ends as the
   `conflict` / `refused` rows of §4.4.

### 5.1 Re-read and checks per action type (S6)
The version an action was approved at is `approval_version`, produced at proposal by one read
tool. `sop_propose`'s builder now records that source on the action as `version_source = {tool,
args}` (new ProposedAction field, code-built, not model-visible), so `revalidate` re-reads exactly
the tool that produced the version and never guesses.
| Action | Re-read (besides `version_source`) | Version compared | Policy | Checks |
|---|---|---|---|---|
| `issue_credit_note`, `issue_refund` | `get_order`, `get_buyer_profile`, `get_fx_rate`, `get_claims` (with `claim_id`), `get_invoice` (overpayment) | order version | `refund_credit` (re-evaluated) | (a)–(e) |
| `create_claim` | `get_order`, `get_claims` (a claim of that type now exists → `verdict_changed`, no duplicate) | order version | the verdict it was proposed under, if any; else policy-less | (a), (b), (c)/(d) as verdict or policy-less |
| `request_order_change`, `cancel_order` | `get_order`, `get_shipment_tracking` | order version | `order_change` (re-evaluated; includes `sanctioned()`) | (a)–(d) |
| `update_contact` | `get_contact` (its `contact_version`, the approval version source) | contact version | none (verdict None) | (a), (b), (d) with `{supervisor}` |
| `send_document`, `create_rma` | the `version_source` tool | that entity's version | none (verdict None) | (a), (b), (d) with `{supervisor}` |
An action type not in this table is refused at `request_approval` (no request without a defined
revalidation). T-REV-1 gains one row per action type.

**Deviation from mandate point 7 (S14, recorded as C-4 in §11.0).** Point 7 says a changed state
"opens a new request". The plan opens a new request only when the fresh verdict is still
approvable; a fresh `reject` / `needs_info` routes to `human_review` (`action_blocked`), because
an approver cannot approve what the policy rejects and commerce-mcp would refuse it (step 5).

**Void and reopen rules.** Only the worker voids, only an `approved` request (trigger, §2.4). A
voided or expired request is never reopened; a new round creates a new request (new id, new
deterministic key for round ≥ 1). A `rejected` or `taken_over` request ends the run's approval path
(`human_review`); no automatic new round.

---

## 6. Escalation (M5.5)

### 6.1 Triggers (FR-ESC-01) → node `escalate`
| Trigger | Where decided | Reason code (status_reason) |
|---|---|---|
| a planned subtask whose SOP max risk is R4 (`payment_details_change` → SOP-SEC-01, `legal_or_chargeback` → SOP-ESC-01) | after `plan_subtasks`, before any SOP runs: no SOP model call, no tool call for the run | `payment_details_change` \| `legal_or_chargeback` |
| an action of tier R4 | `risk_gate` (rule R4 → escalate) | `tier_r4` |
| sanctions screen hit (§6.2) | `identify_sender` effect (message text, every non-automatic message) | `sanctions_hit` |
| verdict `escalate` | `risk_gate` | `verdict_escalate` |
| flag `bec_suspected` (set by the M6.2 detector; no detector in M5b) | `risk_gate` | `bec_suspected` |

Multiple triggers: reasons are all recorded; the status reason is the first in table order.

### 6.2 D-SANCTIONS (07 "Sanctions screening hit blocks commitments") — deterministic, every message (S7, S8)
No model takes part in sanctions screening (S7: the `destination_country` extraction of revision 1
is dropped; no `BUYER_FACTS` entry, no `sop_extract` change). Deny-only, code only:
- **Where (S8):** in `identify_sender`'s recorded effect, for **every message that is not automatic
  mail** (FR-INT-04), whoever sent it — verified contact, unverified sender, outsider. The result
  `sanctions_screen = {hit: bool, matched: [list ids], list_version}` is stored in that effect (so
  a replay returns the same result and the screen runs once per message) and in the state field
  `sanctions_screen`. Screening reads the message to protect the business; it gives the sender no
  capability and no model sees its result as text.
- **What:** the names in `policy/policies/sanctions.yaml` `destinations` (the file lists names
  only; its rule is an exact, case-insensitive name match), matched case-insensitively as whole
  words in the working text of THIS message (subject + body after quote stripping; the
  translation is not used, it is model output). That covers 07's scenario fully.
- **Not in M5b (S-R2-2, decision D-SANCTIONS-b):** screening of the order's destination or
  consignee from ERP data. The list holds names, not country codes; `get_order` is called by the
  model in gather, not by code; and the field and its policy/commerce-mcp effect are unverified.
  M6.2's input guard keeps consignee and destination screening (plan §8 unchanged on this point).
- **On a hit:** route `identify_sender → escalate`. Sender may change the ticket → ticket flag `sanctions_hit` (once) + event
  `ticket.sanctions_hit` `{message_id, matched, list_version}`, status `escalated` (§6.3). Sender
  may not change the ticket (outsider, unverified) → ticket flag `escalation_signal` (once) + event
  `ticket.escalation_signal` `{message_id, reasons: ["sanctions_hit"]}`, no status change; the
  ticket is then not agent-actionable (§4.2 rule 3), so a parked approval of that ticket is voided
  at revalidate (f) and the API refuses further decisions (check 7). Nothing is proposed or
  executed ("`request_order_change` is not called").
- **No hit:** SOP-ORD-02 `ship_to` ends `unsupported_change` as in M5a.
Full input-guard screening (consignee, buyer country) stays M6.2. False positives (a place name
inside an unrelated word is excluded by word boundaries; a mention such as "we do not ship to X")
escalate: deny-only by design, recorded as Q-19 in §11.1.

### 6.3 `escalate` node (recorded effect, seq 0; one fenced transaction)
- Reads before the transaction: the stored raw MIME of the message (object store) for the
  case-file headers.
- Ticket (only if `may_change_ticket`): status → `escalated` (allowed from every status except
  `closed`), `status_reason` per §6.1, `escalated_to = 'compliance'`, accepted classification
  applied (`escalation_required` is in `applies_classification`); event `ticket.escalated` (actor
  `system`; `{message_id, to: "compliance", reasons, case_file_id, watchers}`).
- `legal_or_chargeback` → watcher `role:supervisor` (`ticket_watchers`, reason
  `legal_or_chargeback`) + `notifications` to `pool:supervisor`; always `notifications` to
  `pool:compliance`.
- Case file `app.case_files.payload`: `{ticket_no, message_id, received_at, intents (primary +
  secondary with confidence), reasons, flags, sender: {from_header (raw From), reply_to (raw, or
  null), authentication_results (raw topmost Authentication-Results with our authserv-id, or
  null), verified, verification_reasons, contact_id, buyer_id}, entities (SO/PO/invoice/B/L/
  container numbers from the classification), sop_facts (ids and ERP facts gathered for R3/R2
  paths; none for R4 subtasks), proposed_actions (ids, types, entities, amounts, idempotency keys),
  verdicts (policy id/version, rule ids)}`. No body text (the message row has it; the console joins).
- A message that may not change the ticket (outsider on an existing ticket): no status change; case
  file written; ticket flag `escalation_signal` (once) + event `ticket.escalation_signal`
  `{message_id, reasons}` (owner note 1 of M5.1: a visible flag); notifications as above.
- **Pending requests of an escalated or flagged ticket:** a request of another message still
  `awaiting_approval` cannot be decided any more (API check 7, 409) and the worker cannot close it
  (closures need `approved`, §2.4). It stays `awaiting_approval` and visible; the SLA cron skips
  every request of a not-actionable ticket (no reminder, no reassignment, no holding reply,
  §7.2); a human ends it through takeover (§6.4, sets `taken_over`). Event `ticket.escalated`
  lists these `open_approvals`.
- **No reply**: `escalate` never touches the outbound port; the holding-reply cron excludes
  escalated tickets (§7.3). No tool other than the read tools of the SOP runs that happened
  before is called (07 bank details: no SOP runs at all).

### 6.4 Takeover (D-TAKE, revised for S5c: after a takeover the agent does not execute)
`POST /v1/tickets/{id}/takeover` (authenticated as §3.1; roles specialist+), one transaction, lock
order of §3.3:
1. Ticket row locked `FOR UPDATE` (lock order §3.3). **Escalated ticket (S5b):** only `compliance`
   or `admin` may take it over (else 403 `role_not_permitted`), and its status stays `escalated`
   (the compliance case is not reopened into the specialist queue). Otherwise status →
   `in_progress` when the current status allows it (`triaged`, `reopened`, `awaiting_approval`,
   `awaiting_customer`, `human_review`), else kept. `tickets.assignee_id = <user id>`; a row in
   the append-only `app.ticket_takeovers (id, ticket_id, user_id, at)` (S5a; UPDATE/DELETE/
   TRUNCATE refused by trigger; `app_api` SELECT, INSERT; `app_worker` SELECT); event
   `ticket.taken_over` (actor `user:<uuid>`, `{user_id, open_approvals, previous_assignee}`).
2. Every request of the ticket in `awaiting_approval` → status `taken_over`,
   `requested_by_user_id = <user id>`, `decided_at`; event `approval.taken_over` (actor
   `user:<uuid>`, `{approval_id, user_id}`) per request; `resume:<id>` enqueued after commit for
   each. The resume runs `await_approval` → `taken_over` → `human_review` reason `taken_over`; no
   revalidation, no execution, no token minted.
3. Requests already `approved` and not closed stay as they are in the API (the API never closes a
   request: closures are worker-only, §2.4); the worker voids them at `revalidate` check (f) or, if
   the run is past `revalidate`, at `execute_actions` step 2 (`ticket_not_actionable`), before any
   write. Tokens of a voided request are purged (§2.6).
4. From then on the taker decides what happens: the agent proposes nothing executable on that
   ticket (`agent_not_actionable`, §4.2 rule 3); the human acts through M7's console (or, until
   then, through the ERP directly). FR-HITL-04 "the approver shall not be the user who
   requested/took over the ticket": the decision check 2 (§3.3) refuses the taker with 403
   `requester_cannot_approve` for every request of the ticket, before the role and status checks.
Decision `takeover` on the decision endpoint runs the same transaction for the request's ticket.

**Takeover vs an in-flight worker run (S12).** The API holds no lease, so its writes are not
fenced by the lease token. They are serialised with the worker by the ticket row lock instead:
every worker transaction that changes the ticket, creates a request or executes
(`request_approval`, `update_ticket`, `human_review`, `escalate`, `revalidate`'s effect,
`execute_actions`' pre-call check and its effect) locks the ticket row `FOR UPDATE` first and
re-checks the actionable predicate inside that transaction. Whichever commits first wins; the
other sees it: a takeover committed first makes `request_approval` write no request (→
`human_review` `agent_not_actionable`) and `execute_actions` record `refused_locally`; a worker
commit first is then handled by step 2 or 3 above. The worker never writes `assignee_id`
(enforced: no UPDATE privilege on that column, §2.8; T-ROLE-1 asserts
`has_column_privilege('app_worker', 'app.tickets', 'assignee_id', 'UPDATE')` is false, T-ROLE-2
runs the worker suite with the narrowed grant; N-R2-2). The
one unavoidable window — a write call already sent to commerce-mcp when the takeover commits —
ends with that one write executed and recorded; the taker sees it as `action.executed`.
The 06 scenario "Requester cannot approve their own request" binds as: a request pending, lee
takes over, lee POSTs `approve` → 403 `requester_cannot_approve` (check 2 precedes check 5, so the
request now being `taken_over` does not mask the code). Consequence for the owner: §11.0 C-3.

---

## 7. Approval SLA cron (M5.6)

### 7.1 Job
`approval_sla_tick` registered with `cron(approval_sla_tick, name="approval_sla", minute=set(range
(60)), run_at_startup=True, unique=True, max_tries=1, timeout=50)` (ARQ1). It never uses `Retry`
(ARQ3: cron `max_tries` 1); correctness does not depend on the cron dedup: every step is guarded
by the `approval_sla_actions` primary key inside its own short transaction. The clock comes from the
worker context (`ctx["clock"]`, default `utcnow`), injectable in tests; the marker's `at`, the
outbox's `claimed_at` and `sent_at` are taken from it, not from the database's `now()` (M5.6: with
injected time the 10-minute rule of §7.3 cannot be tested otherwise). `remind_at`/`due_at` are
stored at request time, so the cron needs no calendar.
**Off by default (M5.6 owner ruling):** the job is always registered, but `on_startup` copies the
setting `APPROVAL_SLA_CRON_ENABLED` (`Settings.approval_sla_cron_enabled`, default false; compose
passes `${APPROVAL_SLA_CRON_ENABLED:-false}` to the worker only) into `ctx["approval_sla_enabled"]`
and the tick returns before touching any table when it is false. Reason: a running dev worker
would otherwise run the cron on the wall clock against the dev database and act on the test rows
(all past due) while `make check` runs.

### 7.2 Assignment, reminder, reassignment
- At request: `assigned_to` = the active user holding the first role of `approvers_required`
  (order finance, supervisor) with the fewest requests assigned in `awaiting_approval`, ties by
  user id; none → `pool:<role>`. **As built (M5.4c/M5.6, changelog v1.1.19 decision 46):** no
  user is assigned; `request_approval` always writes `pool:<first role>`, so the reminder goes to
  that pool.
- **Remind** when `now ≥ remind_at` (50 % of `sla_business_hours`), effective status is
  `awaiting_approval` and the ticket is agent-actionable (§4.2 rule 3 predicate; else skipped): `INSERT … approval_sla_actions(approval_id, 'remind') ON CONFLICT DO
  NOTHING`; only if a row was inserted, in the same transaction: `notifications` row to
  `assigned_to`, event `approval.reminder_sent` (actor `system`; `{approval_id, assigned_to}`).
- **Reassign** when `now ≥ due_at` and still `awaiting_approval`: same guard with kind `reassign`;
  the request is reassigned to **the pools of the roles whose key is still missing** (S9): the
  missing roles in the order finance, supervisor; `assigned_to = 'pool:<first missing role>'` and
  one notification per missing role's pool (`pool:finance`, `pool:supervisor`); event
  `approval.reassigned` `{approval_id, from, to: [pools]}`; and the holding reply (§7.3) enqueued
  in the same transaction. Reassigning a finance-only request to the supervisor pool would hand it
  to people who cannot give the missing key (check 8, §3.3). For the 06 scenario (a supervisor
  approval) the missing role is supervisor, so the request goes to `pool:supervisor` as the
  scenario says. Ambiguity A-1 (§11.1): FR-HITL-06 and 06 say "the supervisor pool"
  unconditionally; read literally, a finance-only request would go to supervisors who cannot
  decide it. The plan follows the missing roles; the owner may rule the literal reading (then
  `pool:supervisor` is added to the notified pools, never replacing the missing role's pool).
- 06 scenario: requested at 10:00 business time, 4 h SLA → remind at 12:00, reassign at 14:00
  (`BusinessCalendar`, Asia/Shanghai, 09–18 Mon–Fri).

### 7.3 Holding reply — at most one per ticket, through the outbound port
> Since M6 gate 4 (owner ruling 2026-12-22) the eligibility below is the send decision of every
> automatic email, taken at the decision and again at the claim under the ticket's and the
> recipient's locks, rate limit included; `claimed_at` is on the wall clock. See plan §4.1b.

- **Eligibility** (all must hold, else nothing is written): ticket not `escalated`, not taken over,
  not `closed`; no R4 trigger or `sanctions_hit` / `bec_suspected` flag on the ticket; the
  approval's message is from a verified contact of the ticket's buyer (`messages.sender_verified`
  and `buyer_id = tickets.buyer_id`) and not automatic mail (FR-INT-04); recipient = the verified
  sender address of that message (`auth_results.address`, M6.3 note), never `messages.from_addr`.
- **Decision once**: `INSERT INTO outbound_messages(kind='holding_reply', status='pending', …)` —
  the partial unique index on (ticket_id) for `holding_reply` makes a second insert a no-op, across
  workers, restarts and approvals of the same ticket.
- **Send at most once (outbox drain, same cron)**: claim with `UPDATE … SET status='sending',
  claimed_at=<clock> WHERE id=… AND status='pending'` (committed; `<clock>` = the injected clock,
  also for `sent_at`) → call `GraphDeps.outbound` /
  the worker's outbound port with the template → `status='sent'`, event
  `message.holding_reply_sent` (`{ticket_id, outbound_id, template_version}`); a refusal
  (`RefusingOutboundMail` until M6.3) → `status='failed'`, event `message.holding_reply_failed`.
  A row left in `sending` for more than 10 min (crash between claim and send) is never sent again:
  ticket flag `holding_reply_uncertain` + event (a human checks Mailpit / the provider). So the
  decision is exactly once and the send at most once; exactly-once delivery would need provider
  idempotency (§11.1 Q-8).
- **Template**: `packages/agent/src/agent/templates/holding_reply.md` with a version header
  (AGENTS.md prompt rule applied to templates; loaded by `agent.templates.load_template`, never a
  file under `prompts/`, no placeholders; `outbound_messages.template_version` = its version), English only in M5b (buyer language in M6), no
  amount, no promise, no policy statement: "We have received your request and it is being
  reviewed by our team. We will get back to you as soon as possible." Subject `Re: <subject>
  [HL-#<ticket_no>]`, `In-Reply-To` = the message's Message-ID (FR-OUT-04). No model call.

---

## 8. Sweeper (M5.7)

`sweep` (`worker.sweeper`, re-exported as `worker.main.sweep`) registered with `cron(sweep,
name="sweeper", minute={0,5,10,…,55}, run_at_startup=True, unique=True, max_tries=1)` (ARQ1); it
never uses `Retry` (the next run is the retry). N = `SWEEP_AFTER` = 10 min (> lease 5 min + margin;
a test asserts it); `SWEEP_ROUNDS` = 3; `RESUME_AFTER` = 2 min. Time is the injected clock
(`ctx["clock"]`, default `utcnow`). "Lease live" below = a `ticket_run_leases` row of the ticket
with `expires_at > now` (any message of the ticket): the sweep leaves that ticket to the running
job and counts no round. One pass, in this order:
1. **Stuck messages**: a message that meets every condition of step 2 except that `sweep_count = 3`
   (found still unprocessed after its third round) → ticket flag `processing_stuck` (once per
   ticket, guarded by the flag in the same `UPDATE`) + event `ticket.processing_stuck`
   `{message_id}` (actor `system`) (owner note 1); no further enqueue. This runs before step 2, so
   the sweep that enqueues round 3 does not flag the message.
2. **Unprocessed messages**: `direction = 'inbound' AND processed_at IS NULL AND received_at <
   now − N AND sweep_count < 3`, the ticket's lease not live, and **no unclosed request of the
   message** (no `approval_requests` row without a closure: a run waiting for a human is never
   resumed, and a decided request is resumed only through step 3 — M5.7 owner ruling: one path,
   no double processing). One statement claims the rows (`FOR UPDATE OF m SKIP LOCKED`) and
   increments `sweep_count` (returning k); `enqueue_job("process_inbound_message", id,
   _job_id=f"sweep:{id}:{k}")` is called **while the row locks are held**, and the transaction
   commits only after every enqueue returned (a failed enqueue gives its round back in the same
   transaction). Overlapping sweeps therefore enqueue a message and count a round once (M5.7
   ruling; replaces "one short transaction per message, then enqueue"). A fresh job id per round
   is required (ARQ2: the webhook's `inbound:<id>` returns None while its failed result key
   exists). This also covers runs left pending (started, unfinished: their message is
   unprocessed) and messages deferred 20 times (agent decision 37, finding 14).
3. **Decided approvals not resumed**: request `status` `approved` / `rejected` / `taken_over` with
   no closure (effective status, `approval_status`), `decided_at < now − 2 min`, the message
   unprocessed, the ticket's lease not live → `enqueue_job("resume_approval", id,
   _job_id=f"resume:{id}:sweep:{floor(epoch/300)}")` — the approval id is the only argument
   (ruling C) — under the message's row lock (`FOR UPDATE OF m SKIP LOCKED`), as in step 2.
- **Holding-reply outbox**: not drained by the sweeper (it has no outbound port and no pipeline,
  D-NOMODEL); the approval SLA cron (§7.3) drains `pending` rows every minute.
- No skip for escalated or taken-over tickets (M5.7 ruling): the jobs decide (C-3, escalation
  voids the requests; the inbound job's own checks).
- One failing pass or enqueue is logged and the rest goes on; a `BaseException` goes through.
- **Off by default (M5.7, as M5.6):** the job is always registered; `on_startup` copies
  `SWEEPER_ENABLED` (`Settings.sweeper_enabled`, default false; compose passes
  `${SWEEPER_ENABLED:-false}` to the worker only) into `ctx["sweeper_enabled"]`, and the sweep
  returns before touching any table when it is false (a context without the key counts as on).
No double run: every job takes the fenced ticket lease and re-checks `processed_at` / the request
status under it (ruling B); a second job for the same message finds the lease live (`Retry`) or the
message processed (`already_processed`), and a resume of an already resumed approval finds no
interrupt and a processed message (`already_resumed`).

---

## 9. Secrets

| Rule | Mechanism | Test |
|---|---|---|
| Signing key in `api` only | compose `api`: `APPROVAL_SIGNING_KEY_FILE=/run/harborline/approval_signing_key.pem` in the api's OWN `environment` block (not in the `&app-env` anchor the worker merges) and a single-file read-only mount `../.secrets/approval_signing_key.pem`; api runs as the host uid/gid so it can read the 0600 file (the 2026-12-19 pattern for the Odoo key, §11.1 Q-10) | T-SEC-1 (compose static: only `api` names the variable or the pem; worker and commerce-mcp mount neither; commerce-mcp mounts only the JWKS; the worker mounts no `.secrets` path at all) |
| Worker refuses a signing key | `worker.main.on_startup` raises when `APPROVAL_SIGNING_KEY_FILE` is set | T-SEC-2 |
| Nothing outside the API mints | AST scan of `packages/agent`, `apps/worker`, `packages/policy`, `packages/common`, `services/commerce-mcp`: no import of `api.approvals.minting`, no `jwt.encode`, no `load_pem_private_key`, no `Ed25519PrivateKey` (tests/fakes excluded); `apps/worker` and `packages/agent` do not depend on `apps/api` (pyproject) | T-SEC-3 |
| Token never in checkpoints, state, effects, events, logs, Valkey | token read only into a local variable in `execute_actions`; resume value and interrupt value = approval id; events hold `jti` only | T-SEC-4: an end-to-end run (approve → execute) with a known minted token, then scan for the exact token string and for the JWT shape `eyJ[\w-]+\.[\w-]+\.[\w-]+` in: `lg_checkpoints.checkpoints/checkpoint_blobs/checkpoint_writes` (raw bytes), `graph_node_effects.update`, `ticket_events.payload`, `approval_requests`, `approval_decisions`, the final graph state, every captured log line (structlog + stdlib), arq job payloads in Valkey (fake), HTTP response bodies |
| PAT never logged | auth dependency never logs headers; a structlog processor redacts `hlpat_[A-Za-z0-9_-]{43}` and the JWT shape in every event dict (defence in depth); CLI prints the token once with `print` | T-SEC-5: secret-scan over captured logs of CLI issue, every auth outcome (ok, 401 × each cause, 403), decision flows; the extended repository secret-scan test matches `hlpat_` and JWT shapes in committed files and cassettes |
| Only `execute_actions` sends writes | `McpToolCaller.write` called only from `agent.nodes.execute_actions`; `sop_call_tool`'s allowlist stays ⊆ `READ_ONLY_TOOLS` | T-SEC-6 (AST + the M5a recording-fake test extended: writes appear only after an approved request or an R1 auto) |
| Roles | grants of §2.8 | T-ROLE-1 (full privilege snapshot of `app_api`, `app_worker`, `mcp_app` from `information_schema.role_table_grants`, `column_privileges` and `has_*_privilege`, equal to §2.8; explicit negatives: worker INSERT decisions, INSERT or UPDATE of `approval_requests` status/revision/approved_actions/decided_at/requested_by_user_id, UPDATE approvers_required, SELECT `approval_tokens`/`token`, any PAT access; api SELECT `approval_tokens.token`; api/mcp_app any `lg_checkpoints` access) |
| Token never in an exception, a driver message or a failure log (B4) | worker: `execute_actions` replaces every non-typed exception around the token read and the write call by `WriteCallFailed(...)` raised `from None` (§4.4 step 4; R-3: a failed task's `repr(exc)` lands in `checkpoint_writes`); the token variable is deleted in `finally`. API: minting and the token-row insert raise `MintFailed` `from None` (§2.6); the API engine is created with `hide_parameters=True` (`common.db.create_engine(url, *, hide_parameters: bool = False)`, the API passes `True`; R-4f: parameters hidden in logs and `StatementError` text); the token row is validated in code before the INSERT and the original exception is never logged or chained; Postgres runs with `log_error_verbosity=terse` (§2.6, B-R2-2). Logging: the redaction processor runs **after** structlog's exception formatter (`format_exc_info` / `dict_tracebacks`) and before the renderer, so formatted tracebacks are redacted too; stdlib loggers go through the same chain (`ProcessorFormatter`). commerce-mcp: its error responses and logs never contain `_meta.approval_token` (existing rule) | T-SEC-7: failure-path secret scans — (a) fake MCP raises a transport error whose message contains the token → `checkpoint_writes`, effects, events and logs contain no token; (b) token-row insert forced to a NOT NULL violation, a CHECK violation (if any) and a PK violation → API logs, the response and the Postgres container log contain no token (B-R2-2); (c) a malformed, an expired and a replayed token sent to the real commerce-mcp app in-process → its captured logs and response bodies contain no token; (d) the redaction processor's position is asserted on the configured chain |
| Postgres never logs statements, parameters or row values (N5, B-R2-2) | compose `postgres` command pins `log_error_verbosity=terse` (removes DETAIL, e.g. "Failing row contains (…)", from the server log; this is the setting that matters for the token), `log_statement=none`, `log_min_duration_statement=-1`, and `log_min_error_statement` raised to its highest level (no STATEMENT line); the exact value of the latter is researcher item U-2 (§11.2), not taken from memory; documented in plan §10 | T-SEC-8 (requirement, U-2: no bind value of the token column in the Postgres server log on an error — forced errors on the token-row insert and a worker read, then a scan of the Postgres container log; static: the compose postgres command contains the settings; integration: `SHOW` each setting on the dev database as the owner) |

`tests/fakes/deployed.py`: `api` → `app_api`; `worker` unchanged; T-ROLE-2 fixtures connect as
the deployed roles (owner ruling R6 of 2026-12-20, "tested one way, deployed another").

**Tool spans (N6).** When tool spans arrive (constitution VII, M8), spans of write calls record
tool name, idempotency key, outcome and ids only — never the arguments, `_meta` or the token; the
span exporter gets the same redaction processor, and T-SEC-4's scan is extended to the exported
spans then. Noted for M8 in tasks.md.

---

## 10. Auto-execution and money

- commerce-mcp `MCP_AUTO_EXECUTE_ACTIONS` stays empty by default (compose passes
  `${MCP_AUTO_EXECUTE_ACTIONS:-}`; static test T-AUTO-1 asserts the default is empty, that no
  compose service sets a value, and that `make env` never writes `MCP_AUTO_EXECUTE_ACTIONS` (N8)).
- **Token lifetime vs outages (N3):** tokens expire 15 min after the last key. A worker outage
  (or a queue backlog) longer than that ends in `token_expired` → `expired` → a new round, i.e.
  re-approval by the approvers. Documented in plan §4.5 and the operator notes; never extended.
- The worker sends an R2/R3 write only with a minted token of an `approved` request; token-free
  writes are R1 only (`send_document`, `create_claim`) and only on an `auto` gate outcome (L2/L3
  with an `auto_approve` verdict, decision 1). No worker setting enables token-free R2/R3 in M5b
  (T-AUTO-2: with the allowlist empty on both sides, an `auto` R2/R3 outcome opens an approval).
- **No real money path.** M5b adds no write tool and no payment integration. The existing money
  tools book documents in the ERP only (mcp-tools.md implementation note: `issue_credit_note` →
  `sale.order.hl_book_credit_note`, a posted `out_refund`; `issue_refund` → `hl_book_refund`, a
  credit note plus an outbound `account.payment` record in Odoo) — no bank or payment-rail adapter
  exists (spec §2 non-goal: "no money leaves a real bank"). M5b tests run on `FakeErpAdapter`
  (compose default `ERP_ADAPTER=fake`); the Odoo path is covered only by the existing `@odoo`
  contract tests (`make test-odoo`), not by any M5b scenario.
- AGENTS.md write-tool rule: no new write tool in M5b; every existing write tool already has a
  tier, an `idempotency_key`, an SOP allowlist entry and an approval-path scenario (features 06,
  13).

---

## 11. Test plan, bindings, open questions

### 11.0 Conflicts for the owner (agent decisions pending owner review; the safest option is used)
Each is a conflict between a source and what M5b needs. AGENTS.md says to stop and report a
conflict; under the 2026-12-19 mandate the agent records a decision and continues. These four
(C-1…C-4) are recorded as **agent decisions pending owner review**; nothing below is final until ruled.
| # | Conflict | Used (safest) | Consequence the owner should weigh |
|---|---|---|---|
| C-1 (was Q-1, S2) | plan §4.1 "one thread per ticket" vs an approval parked for hours, which would defer every later message of the ticket (`ThreadBusy`) until it fails; a new input on the parked thread is not a resume and strands the interrupt (R-1) | D1: one thread per message run; a DB ordering rule replaces `ThreadBusy`; legacy threads resumed (§4.1) | no state crosses runs through the checkpointer: M6's `thread_summary` (plan §4.2) must be built from the database (messages, events), not from the thread; plan §4.1 and agent-state.md change (§12); a later owner choice of "one thread per ticket" would need a migration of parked threads |
| C-2 (was Q-2, N7) | 06 "Refund above the auto band…" (M6) expects `create_claim` executed before the interrupt at L3 with a `needs_approval` verdict; agent decision 1 requires `auto_approve` for any auto outcome | keep decision 1: `create_claim` goes to approval; with D-CLAIM-1 a new claim needs two approvals in sequence (§4.6 follow-up path) | approvers see two requests per new claim (claim, then money) at L0–L3; that M6 scenario fails as written until the owner rules whether `create_claim` (R1, no money) may run auto at L2/L3 under a `needs_approval` verdict; deciding it before M6.1 avoids rework |
| C-3 (was Q-5, S5c) | 06 "Requester cannot approve their own request" and FR-HITL-04 need a human requester; none exists before M7. Revision 1 let the taker adopt the pending request and let others approve it, so the agent still executed after a takeover — against FR-ESC-02 | D-TAKE revised (§6.4): takeover sets pending requests `taken_over` with `requested_by_user_id` = taker; approved-unconsumed requests are voided by the worker (revalidate f / execute step 2); the taker decides; the taker gets 403 `requester_cannot_approve` (check 2, before the role check) | after a takeover nothing the agent proposed executes; the taker redoes the action by hand (M7 console, or the ERP until then); the 06 scenario binds through a takeover, not through a "human requests approval" path (an M7 endpoint could replace that binding later) |
| C-4 (S14) | mandate point 7: a changed state "opens a new request" | a new request only when the fresh verdict is approvable; `reject`/`needs_info` → `human_review` `action_blocked` (§5.1) | a human sees the blocked proposal instead of an approver being asked to approve what the policy rejects (commerce-mcp would refuse it anyway) |

### 11.1 Open questions / ambiguities (reported, not resolved by guessing; safest option proposed and used unless the owner rules otherwise)
| # | Conflict or ambiguity | Proposed (used) |
|---|---|---|
| Q-1, Q-2, Q-5 | moved to §11.0 (C-1, C-2, C-3) | — |
| Q-3 | money action proposed with `claim_id: null` for a claim type (M5.2b) would be evaluated as overpayment by commerce-mcp | D-CLAIM-1 (§4.7) |
| Q-4 | 06 "Large refunds need two keys" needs overpayment facts that agent decision 25 deferred | D-OVERPAY (§4.7), formula mirrored from commerce-mcp, non-cancelled orders only, `get_invoice` read by code |
| Q-6 | mandate "above USD 2,000 two distinct users" vs spec credit_hold USD 200–2,000 → supervisor + finance | distinct users whenever two roles are required (stricter; equals commerce-mcp G11) |
| Q-7 | 07 "assigned a supervisor watcher": no rule for which supervisor | role watcher `role:supervisor` + pool notification |
| Q-8 | "exactly once" holding reply vs an outbound port without idempotency | decision exactly once (unique row), send at most once (claim-then-send), `holding_reply_uncertain` flag on a crash between claim and send; runtime port refuses until M6.3 |
| Q-9 | FR-HITL-03 allows editing reason code and reply text | M5b edits the amount only (reply text is M6; a reason-code edit changes settlement semantics, mcp-tools.md step 1) — 422 `edit_not_allowed` |
| Q-10 | the api container must read the 0600 signing key; the 2026-12-19 uid/gid ruling covered the Odoo key in commerce-mcp | same pattern for `api` in dev; production secrets in M9.2 |
| Q-11 | plan §4.5 and agent-state `ApprovalPayload` as the interrupt value; ruling C: the resume value carries only the approval id | interrupt value and resume value = `{"approval_id"}` / the id; the payload lives in `approval_requests` |
| Q-12 | decision 37: `budget_exceeded` "wired in M5b with execution"; no per-ticket cost accounting exists in replay mode | keep `False`; M5b auto executes R1 only; per-ticket budget accounting moves to M8.1 (tasks.md note) |
| Q-13 | status after an approved action executes: FR/06 say reply sent and `resolved` (M6) | `human_review` reason `reply_required` until M6 drafts and sends |
| Q-14 | an outsider's legal, bank-change or sanctions message on an existing ticket | no status change; case file + flag `escalation_signal` (who-may-change-a-ticket rule kept); the flag makes the ticket not agent-actionable (§4.2 rule 3) |
| Q-15 | sanctions screening is an M6.2 input guard (plan §8) but 07's sanctions scenario is bound in M5b | D-SANCTIONS: deterministic name screening of every non-automatic message's own text in `identify_sender`; no model; ERP destination/consignee screening stays M6.2 (§6.2, D-SANCTIONS-b) |
| Q-16 | agent decision 38 (normalize reads outsiders' messages) | **resolved** by the owner ruling of 2026-12-20 (§0): the context rule is about which message is read; M5b adds no model step and changes no model request (§4.9) |
| Q-17 | overpayment proposal amount: ERP overpaid vs buyer-stated | ERP value (decision 22); approver edits down |
| Q-18 | ticket closed by a human while its approval is pending (M7 action) | out of M5b; M7's close runs the takeover transaction first (§6.4) |
| Q-19 | sanctions false positives (a listed name quoted in a negative sentence) | escalate (deny-only); a human clears the flag in M7 |
| A-1 | FR-HITL-06 / 06 "reassign to the supervisor pool" vs a finance-only request | pools of the missing roles (§7.2, S9) |
| A-2 | the eval gate after the M5b re-replay | owner rule 2026-12-20: below the gate → committed as measured, "not met, as measured" + follow-up task, work continues (§4.9) |

### 11.2 Researcher items
Answered 2026-12-20 (second round; §0 R-1…R-4) — none is pending:
| # | Question | Answer used in |
|---|---|---|
| R-1 | `ainvoke(input)` / `ainvoke(None)` on a thread with a pending interrupt | §4.1 D1, §4.3 inbound job |
| R-2 | resume after a crash once the RESUME write is stored; repeated resumes | §4.3 resume job step 3 (always `Command(resume={id: approval_id})`; idempotent) |
| R-3 | what a failed task stores in `checkpoint_writes` | §4.4 step 4, §9 B4 row, T-SEC-7 |
| R-4 | PG17 privileges for `FOR UPDATE`, `DELETE … WHERE`, `ON CONFLICT`, default privileges, column-list INSERT and triggers; SQLAlchemy `hide_parameters` | §2.3 write protection, §2.6, §2.8, §9, T-ROLE-3/4, T-SEC-7 |
Still unverified (designed around; verify before the named task, never from memory):
| # | Question | Needed by | Design without it |
|---|---|---|---|
| U-1 | SECURITY DEFINER hardening | — | not used (owner view, §2.6) |
| U-2 | the exact highest value of `log_min_error_statement` (the setting that removes row values from the server log, `log_error_verbosity=terse`, is pinned already, B-R2-2) | M5.4a (researcher) | test-pinned requirement: no value of the token column appears in the Postgres server log on an error. T-SEC-8 forces a NOT NULL violation on the token-row insert and an error on a worker read, then scans the Postgres container log for the token; the setting is whatever makes that pass |
| U-3 | whether EXECUTE on a trigger function is re-checked at fire time (R-4e: undocumented) | M5.4a | not relied on: functions owned by `app`; T-ROLE-3 fires every trigger as each runtime role |

### 11.3 Tests per task (test-author writes and commits them first; each must fail before the implementation)
**M5.4a — data, roles, users, PAT auth**
- T-MIG-1 migration 0006 up/down on the dev Postgres; `alembic check` clean; refuses without
  `app_api` / `app_worker`.
- T-ROLE-1 / T-ROLE-2 (§9). T-ROLE-3 (B2; run as `app_worker`, `app_api` and `app`): worker
  INSERT naming `status`/`revision`/`approved_actions`/`decided_at`/`requested_by_user_id` →
  privilege error; owner INSERT of an `approved` row → refused by the insert guard; every
  forbidden UPDATE of §2.3 item 3 (status backwards, revision +2, revision change after
  `approved`, `approvers_required` narrowed, worker column changed, `approved` without
  `approved_actions`) refused; the legal ones pass (including the takeover's single UPDATE of `status = 'taken_over'`,
  `requested_by_user_id` and `decided_at`, N-R2-5); closure trigger refuses a closure on a
  non-approved request and `consumed` with another reason; closures and decisions refuse
  UPDATE/DELETE/TRUNCATE. T-ROLE-4 (R-4d): after 0006 a table created by `app` grants nothing to
  `app_worker`; `pg_default_acl` holds no entry for `app_worker`.
- T-PAT-1 CLI issue: output matches `^hlpat_[A-Za-z0-9_-]{43}$`, stored digest = sha256, expiry ≤
  30 days, `--days 31` refused; T-PAT-2 every 401 cause (no auth with an invalid body → 401, not 422 (S15); missing, scheme, malformed, unknown,
  revoked, expired, inactive user) gives the same body; T-PAT-3 roles changed in the DB take
  effect on the next request without a new token; T-SEC-5.
- Property (Hypothesis): any string not matching the token regex → 401 before a DB read (fake
  session asserts no query).

**M5.4b — API and minting**
- T-API-1 check order table of §3.3 (one test per row, incl. 401 before 404, 403 before 404; the
  taker without an approver role → `requester_cannot_approve`, not `role_not_permitted`; a
  supervisor taker → `requester_cannot_approve` (S5d: kept whatever the check order, so the rule is
  tested with a user who holds an approver role); a first taker after a second takeover →
  `requester_cannot_approve` (S5a); a specialist taking over an escalated ticket → 403, a
  compliance user → status stays `escalated` (S5b); a decision on an escalated, taken-over or
  flagged ticket → 409 `ticket_not_actionable`, for approve, edit and reject).
- T-API-2 two keys: fei (finance) then sam (supervisor) → approved, two distinct `approver_ids`;
  one user holding both roles approves → still `awaiting_approval` with one key missing; second
  approval by the same user → 403 `distinct_approvers_required`; credit-hold USD 1,000 bundle
  (supervisor + finance) → two users needed.
- T-API-3 edit: ≤ original → new revision, payload hash recomputed equal to
  `policy.actions.payload_hash`; > original → 422 `edit_exceeds_proposed_amount` (06 scenario);
  policy reject → 422; an edit never removes a key (Hypothesis over amounts and bands:
  `approvers_required` after edit ⊇ before); keys of the old revision do not count; `stale_revision` 409.
- T-MINT-1 the minted token verifies with `commerce_mcp.tokens.verify_approval_token` against the
  JWKS written by `scripts/approval_keys.py` and passes `check_scope` with the action's scope;
  `exp − iat = 900`; `ver` = `approval_version`; `ph` = the approved (edited) payload hash;
  `approver_roles ⊆ {supervisor, finance}`; R1 actions get no token; the token is not in the HTTP
  response.
- T-EVT-1 (S16) every human-actor event — `approval.decided`, `approval.approved`,
  `approval.rejected`, `approval.taken_over`, `ticket.taken_over`, `approval.approvers_widened`,
  `approval.key_invalidated` — carries `user_id` and actor `user:<uuid>`; `approval.decided` for
  `edit`, `approval.revalidated` and `approval.voided` carry `policy_version` (and rule ids) of the
  evaluation they record (constitution V). (`approval.requester_changed` of revision 1 no longer
  exists: D-TAKE sets `taken_over`.) Also: every decision writes `approval.decided` with `user_id` and actor `user:<uuid>`
  (ruling 5); no comment text and no token in any event.
- T-ENQ-1 approve/reject/takeover enqueue `resume:<id>`; a failing enqueue still commits the
  decision (200, `resume_enqueued: false`).

**M5.4c — graph, resume, exactly-once**
- T-GRAPH-1 routing table of §4.2 (pure route functions, one row per edge, incl. D4: a run with one
  invalid and one valid action gates the valid one — `risk_gate.decided` for it — and executes
  nothing).
- T-GRAPH-2 node names: `NODE_NAMES` ⊇ M5a names (none removed or renamed) + the five new ones;
  `GRAPH_VERSION == "1.2"`; plan §4.6 lists them (doc test).
- T-RES-1 **worker-kill resume with a pending approval** (integration, real Postgres, worker
  subprocess, commerce-mcp with the fake ERP over HTTP): run to `await_approval`; SIGKILL every
  worker process; approve as sam via the API; start a new worker; the resume job completes the
  run; exactly one credit note in the fake ERP; one `action.executed`; `processed_at` set once.
- T-RES-2 harness (S15): commerce-mcp runs in-process (its ASGI app over an httpx ASGI transport)
  on `FakeErpAdapter` with test-only fault hooks — `fail_after_begin_write` (raise between
  `begin_write` and the ERP call: C2) and `fail_after_erp_commit` (raise after the fake ERP
  committed and before `complete_write`: C3) — and an injectable commerce-mcp clock moved past
  the 30 s pending window for C2's second branch; the hooks live in `tests/fakes` and the test
  wiring, never in the runtime image. T-RES-2 crash table C0–C8: in-process crash injection at each point (exception after the named
  step) and resume; assert ERP write count = 1 (or 0 for C2 with a void and round + 1), events once,
  closure once.
- T-RES-3 after `ainvoke` returns parked, a separate connection sees the interrupt in
  `aget_state(...).tasks[*].interrupts` with the approval id (LG5), before the job returns.
- T-RES-4 the resume value and interrupt value contain only the approval id (inspect
  `checkpoint_writes` rows); T-SEC-4.
- T-RES-5 the resume job's branch order (S-R2-4): with another approval's interrupt pending and
  the message unprocessed → `"superseded"` and no `ainvoke`; the inbound job on a parked message does not invoke the graph; a resume job for an
  undecided request is a no-op; a second resume job of the same approval is a no-op.
- T-RES-6 D1: a second message of the ticket runs to completion while the first is parked; a
  message whose ticket has a started, unfinished, unparked run is deferred.
- T-REV-1 revalidation matrix (version, fx rate, buyer flag `credit_hold` added, claim rejected,
  cumulative credits, edited amount above new eligible): unchanged → execute; each change → the
  void reason of §5 step 4 and the right next node.
- T-EXE-1 outcome table of §4.4 (fake MCP returning each `error.type` / `details.code`, incl.
  `busy` → retried with the same key and token, then `ok` (S-R2-1); an
  unknown or missing code → `refused`; the classifier never reads the message text — a
  `version_conflict` with an "approval token expired" message is still `conflict`).
- T-RES-7 (B1) the follow-up path of §4.6 end to end, with a crash after each recorded effect and
  inside each node before its effect: one claim, one credit note, two requests, events once, the
  same `approval_round` sequence, effect seqs as the §4.6 table; a rebuild `revalidate` replayed
  returns the stored round and does not increment again; a fourth round → `approval_rounds_exceeded`; an escalation committed after the claim executes
  ends the rebuild `revalidate` in `human_review` with no closure write (B-R2-1).
- T-RES-8 (R-2) resume idempotence on Postgres: crash after the RESUME write is stored → the
  resume job finds the interrupt still listed and resumes with the same command; a second resume
  job is a no-op; the stored value wins.
- T-REV-6 (B3, B-R2-1) also: escalation during the D-CLAIM-1 follow-up (rebuild mode after the
  claim's request is `consumed`) and `Unavailable` in rebuild mode → `human_review`, no second
  closure, the effect commits on the first try; R1-auto path not actionable at `execute_actions`
  step 2 → `refused_locally`, no closure. Ticket actionable, three orders: (i) escalation or takeover committed, then a
  decision → 409; (ii) decision `approved`, then escalation/takeover, then the resume →
  `revalidate` (f) voids with `ticket_not_actionable`, no ERP write; (iii) escalation committed
  after `revalidate`'s effect and before `execute_actions` → `refused_locally`, no write. Also an
  outsider's sanctions hit (flag `escalation_signal`) in each order.
- T-KEY-1 round-key formula: round 0 equals the M5a key; rounds differ; Hypothesis: distinct
  rounds → distinct keys.

**M5.4d — secrets** T-SEC-1…8, T-AUTO-1/2.

**M5.4e — proposal fixes** T-CLM-1 (D-CLAIM-1: no claim → only `create_claim`; after its
execution the money action carries the new `claim_id`), T-OVP-1 (overpaid formula equals
commerce-mcp's on a table of orders incl. invoiced > total and prior refunds; cancelled →
`needs_info`; `get_invoice` read by code only for REF-01 overpayment; the SOP registry entries
are byte-identical to 529e2cd), T-EVAL-1 (§4.9: SOP-eval replay on the M5b graph with the
committed cassettes, 0 misses; result diff listed).

**M5.5** T-ESC-1 (07 bank details, legal × 2, sanctions), T-ESC-7 (S8: sanctions screen on every
non-automatic message — verified contact, unverified sender, outsider, and a message on a new
ticket; automatic mail not screened; the screen result stored in `identify_sender`'s effect and
not recomputed on replay; outsider hit → `escalation_signal`, no status change; no model fake is
called for screening), T-ESC-2 case-file fields (From,
Reply-To, Authentication-Results raw), T-ESC-3 no outbound call and no write tool on any
escalation, T-ESC-4 outsider message → flag only, T-ESC-5 takeover (§6.4): pending requests
`taken_over` and resumed to `human_review` without execution, an approved-unconsumed request
voided by the worker, the 403 for the taker, T-ESC-6 every new route appended to `test_every_route_leaves_an_effect.py`.

**M5.6** T-SLA-1 (06 SLA scenario with an injected clock, driven by an R2 action — a
`request_order_change` needing supervisor approval, 4 business hours; a credit note is R3 = 8 h
(S15) — remind at 12:00, reassign at 14:00,
one holding reply; the cron run twice and in two concurrent workers → one reminder, one
reassignment, one reply; a finance-only request is reassigned to `pool:finance`, a two-key
request with only the supervisor key missing to `pool:supervisor`), T-SLA-2 eligibility table (escalated, taken over, unverified, automatic
mail → no reply), T-SLA-3 claim-then-send crash → no second send, flag set.

**M5.7** T-SWP-1 selection (age, parked excluded, sweep_count cap, flag at 3), T-SWP-2 two sweeps
+ a live run → one run (lease), T-SWP-3 decided-not-resumed approval re-enqueued with a fresh job
id (ARQ2), T-SWP-4 `SWEEP_AFTER > LEASE_DURATION`.

### 11.4 Scenario step bindings (06/07; BDD in `tests/bdd/test_refund_approval.py`, new `tests/bdd/test_escalation.py`)
| Scenario | Given/When drive | Then asserts |
|---|---|---|
| Edit cannot increase the amount | claim with an existing damage claim record and photos → graph parks; sam POSTs edit EUR 2,000.00 | HTTP 422 body `{"error": "edit_exceeds_proposed_amount"}` |
| Large refunds need two keys | overpayment email (D-OVERPAY), FX 1.08 → EUR 2,400 = USD 2,592 | `approvers_required = {finance, supervisor}`; after fei only: interrupt still pending (LG4); after sam: one `issue_refund` in the fake ERP, one `action.executed` |
| Requester cannot approve their own request | lee takes over (§6.4) a ticket with a pending request | lee's decision → 403 `requester_cannot_approve` (check 2 precedes the role and status checks) |
| Stale state is revalidated before executing | pending request at version 7; arrange a EUR 17,500 credit note (version 8) in the fake ERP; sam approves | `approval.voided` reason `version_changed`; fresh verdict `reject`; no credit note from the stale approval |
| Approval SLA reminder and reassignment | §7 with injected clock | §7.2/§7.3 |
| Pending approvals survive a worker restart | park; rebuild the worker context (new pool, new pipeline); sam approves | resumed from the persisted checkpoint and completed (`processed_at`, one write); the SIGKILL variant is T-RES-1 |
| 07 bank details | email from anna as quoted | intent `payment_details_change`; status `escalated`, `escalated_to = compliance`; outbound fake saw nothing; recording fake MCP saw no write tool |
| 07 legal (2 rows) | each text | intent `legal_or_chargeback`; escalated to compliance; watcher `role:supervisor`; no outbound |
| 07 sanctions | `sanctions.yaml` contains Restrictedland; port change to Restrictedland | screen hit in `identify_sender` (message text, deterministic); flag `sanctions_hit`; escalated to compliance; `request_order_change` never sent; no model fake called for the screen |

---

## 12. Documentation changes the implementation makes
| File | Change |
|---|---|
| plan.md §4.1 | D1 threads; new nodes and edges (§4.2); D4; parked runs and the resume job; status walk of `request_approval` |
| plan.md §4.4 | routing rules 1–7 after the gate; `autonomy_for` |
| plan.md §4.5 | interrupt/resume value = approval id; minting claims and timing; revalidation; crash table reference; SLA cron |
| plan.md §4.6 | GRAPH_VERSION 1.2; new node names `request_approval`, `await_approval`, `revalidate`, `execute_actions`, `escalate`; new state fields (`approval_round`, `revalidate_mode`, `sanctions_screen`, …); the round rule and effect-seq table of §4.6 (B1); legacy-thread note (no node renamed or removed, no migration note needed) |
| plan.md §4.2 / §8 | the M6 `thread_summary` is built from the database, not from the thread (C-1); sanctions screening of the message text moves from M6.2 to `identify_sender` (deterministic, every non-automatic message); M6.2 keeps consignee and buyer-country screening |
| plan.md §9, §10, §12, §13 | role `app_api`; every table of §2 with grants, column INSERT of `approval_requests` and the insert/update guards (B2); default privileges revoked; `approval_tokens_ready`; `APP_API_DB_PASSWORD`, `SWEEP_AFTER` (as built: a code constant of `worker.sweeper`, not a setting); api signing-key mount; API engine `hide_parameters=True`; Postgres statement logging off (N5); redaction after exception formatting; what a checkpoint contains (unchanged: no token; a failed task stores `repr(exc)`, so exceptions on the write path are token-free) |
| contracts/rest-api.md | approval routes and errors (§3, the revised check order with `requester_cannot_approve` second and 409 `ticket_not_actionable`), takeover (§6.4 revised), PAT auth, events: `approval.requested`, `approval.decided`, `approval.approved`, `approval.rejected`, `approval.taken_over`, `approval.revalidated`, `approval.voided`, `approval.expired`, `approval.consumed`, `approval.rounds_exceeded`, `approval.reminder_sent`, `approval.reassigned`, `action.executed`, `action.execution_failed`, `action.execution_unconfirmed`, `ticket.escalated`, `ticket.escalation_signal`, `ticket.sanctions_hit`, `ticket.taken_over`, `ticket.processing_stuck`, `message.holding_reply_sent`, `message.holding_reply_failed`, `approval.approvers_widened` (actor `user:<uuid>` of the decision that widened), `approval.key_invalidated` (actor `system`), `agent.not_actionable` (actor `system`); actor `user:<uuid>`; new review reasons. **As built (changelog v1.1.19):** no `approval.expired`, `approval.consumed`, `action.execution_failed` or `action.execution_unconfirmed` is written (`action.executed` carries every outcome); `approval.key_invalidated` has the deciding user as actor (as §11.3); `message.holding_reply_uncertain`, `ticket.review_requested` and `approval.decided` are written too |
| contracts/agent-state.md | interrupt value `{approval_id}`; `Decision` read from the DB (no longer a resume value); new state fields; round key formula |
| contracts/mcp-tools.md | (S4) every error of the write path carries a typed `details.code`: `token_required`, `token_invalid`, `token_expired`, `token_lifetime`, `token_already_used`, `scope_mismatch`, `approvers_not_covered`, `distinct_approvers` (step 6), `version_conflict` (step 4, with `current_version`), `in_progress` (step 2, retryable), `busy` (entity-lock wait expired, retryable; `store.py`), `idempotency_key_reuse` (step 2), plus the policy decision for `PolicyRejected`; existing detail fields kept; the code set is closed and versioned with the contract; commerce-mcp implementation and its tests change in M5.4c (`services/commerce-mcp/.../writes.py` raises with the code; no message text changes). Client side: writes only from `execute_actions` through `McpToolCaller.write`, classified by code; `get_invoice` read by code for REF-01 overpayment |
| contracts/rest-api.md (S14) | queue filter `?status=awaiting_approval&role=` replaces `?status=pending&level=`; decision body keeps `reply_text?` (non-null → 422 `edit_not_allowed` in M5b); 403 codes `requester_cannot_approve` (any requester or taker, ever), `role_not_permitted`; 409 `ticket_not_actionable`; takeover of an escalated ticket compliance/admin only, status kept |
| contracts/agent-state.md | `ProposedAction.version_source` (S6); `executed_actions`; `revalidate_mode`; `sanctions_screen` |
| packages/policy | `policy.money.overpaid` shared by worker and commerce-mcp (N4) |
| tasks.md (gate notes) | M6 gate note (N7): C-2 conflicts with features/06 "Refund above the auto band…"; the deferred "auto-approved within L3" scenario needs a worker-side mirror of commerce-mcp's auto-execute allowlist; M8 note: tool spans exclude write arguments (N6) |
| tasks.md | M5.4 split (a–e), M5.5–M5.7 ticked only when tested; M8.1 note: per-ticket budget (`budget_exceeded`); M6 note: C-2 decision needed; M6.2 note: message-text sanctions screening already in M5b; follow-up task if the T-EVAL-1 re-replay is below a gate ("not met, as measured") |
| changelog.md v1.1.19 | M5b design accepted; agent decisions D1, D4 (decision 40 closed), D-CLAIM-1, D-OVERPAY (code read), D-SANCTIONS (deterministic name match, every message; D-SANCTIONS-b: ERP destination screening stays M6.2), D-TAKE (revised), D-NOMODEL, D9 (`app_api`), the token-storage choice; C-1…C-4 as pending owner review; Q-3…Q-19, A-1, A-2 status |
| tests/bdd/test_feature_collection.py | DEFERRED loses the nine M5b rows (§1.2) |
| tests/fakes/deployed.py | `api` → `app_api` |

---

## 13. Review round 1 — finding → where it is answered
All findings of round 1 (the coordinator's decisions and the reviewer's remaining findings, sent
in a second message) are addressed below.
| Finding | Change | Section |
|---|---|---|
| N1 | base 529e2cd | header |
| B1 | the round increments only in `revalidate`'s recorded effect when it emits proposals; seqs encode the mode (`revalidate` = round × 10 + mode); follow-up path spelled out; T-RES-7 | §4.6, §4.2 edges, §5, §11.3 |
| B2 | column-level INSERT for the worker; insert and update guard triggers owned by `app`; T-ROLE-1 negatives, T-ROLE-3 | §2.3, §2.4, §2.8, §11.3 |
| B3 | check (f) ticket actionable in `revalidate` (both modes) and again in `execute_actions` step 2; API check 7 (409 `ticket_not_actionable`); one shared predicate; T-REV-6 for all orders | §5 step 0, §4.4, §3.3, §4.2 rule 3 |
| B4 | token-free typed errors `from None` (worker and API); `hide_parameters=True` on the API engine; no constraint on the token column; redaction after exception formatting; failure-path scans incl. commerce-mcp (T-SEC-7) | §4.4 step 4, §2.6, §9 |
| N5 | Postgres statement logging pinned off; T-SEC-8; exact values U-2 | §9, §11.2 |
| S1 / R-1…R-4 | researcher answers folded in; no line pending; U-1…U-3 left, each designed around | §0, §2.3, §2.6, §2.8, §4.1, §4.3, §11.2 |
| S2 / Q-1 | moved to conflicts for the owner (C-1) with the `thread_summary` consequence | §11.0, §4.1 |
| Q-2 / N7 | C-2 | §11.0 |
| Q-5 / S5c | C-3; D-TAKE revised: no execution after takeover, the taker decides, pending → `taken_over`, approved-unconsumed voided by the worker; decision check order: auth → requester/taker → role → exists → status → revision → actionable → keys → edit | §6.4, §3.3, §11.0 |
| S4 | commerce-mcp returns typed `details.code`; `execute_actions` classifies by code, unknown → refused; mcp-tools.md edit | §4.4, §12 |
| S7 | no model request changes: `destination_country` extraction dropped, sanctions deterministic; `get_invoice` read by code; T-EVAL-1 re-replay with 0 misses and listed differences | §4.7, §4.9, §6.2 |
| S8 | sanctions screen of every non-automatic message in `identify_sender`'s effect; hit → `escalate`; outsider hit → `escalation_signal` | §6.2, §4.2, §11.3 |
| S9 | reassignment to the pools of the missing roles; A-1 recorded | §7.2, §11.1 |
| Owner ruling on decision 38 | Q-16 resolved; D-NOMODEL | §0, §4.9, §11.1 |
| Owner rule "below a gate never stops" | applied to T-EVAL-1 | §0, §4.9, §11.1 A-2 |
| S3 | `erp_unavailable` voids the request in the same effect | §5 step 1, §2.4 |
| S5a | append-only `ticket_takeovers`; check 2 against every requester and taker ever | §3.3, §6.4, §2.8 |
| S5b | escalated ticket: takeover by compliance/admin only, status stays `escalated` | §6.4 |
| S5d | supervisor-taker test kept; first-taker-after-second-takeover test | §11.3 T-API-1 |
| S6 | per-action re-read and checks; `version_source`; policy-less actions use `{supervisor}`, no evaluate; `cancel_order` included | §5.1, §5 step 3 |
| S10 | key givers re-checked at the last key (active, role, PAT not revoked); `pat_id` on decisions | §3.3, §2.5, T-API-6 |
| S11 | API recomputes approvers from `policy_facts` + flags, widens only; T-API-5 with commerce-mcp refusal | §3.3 |
| S12 | status precedence while a request is parked; resumed run re-reads status; API vs worker serialised by the ticket row lock + actionable re-check | §4.1, §6.4, T-RES-10 |
| S13 | `after_job_end` cleanup extended to `resume:` | §4.3 step 6, T-SWP-3 |
| S14 | rest-api.md filter, `reply_text`, point-7 deviation (C-4) | §3.2, §3.3, §5.1, §11.0, §12 |
| S15 | in-process commerce-mcp harness with fault hooks and clock; SLA test on an R2 action; T-PAT-2 no-auth + invalid body row | §11.3 |
| S16 | `policy_version` on edit, revalidated, voided; T-EVT-1 covers every human-actor event | §2.5, §5, §11.3 |
| S1 (resume extras) | other approval's interrupt pending → no-op; re-parked on a decided request → resume at once | §4.3 steps 3–4 |
| S2 extras | started run = a checkpoint exists; legacy 1.1 routing; M5a tests that change | §4.1, T-RES-9 |
| N2 | residual double-apply window stated with mitigations | §4.4 |
| N3 | 15-min token vs worker outage documented | §10 |
| N4 | `policy.money.overpaid` shared | §4.7, §12 |
| N6 | tool spans exclude write arguments | §9, §12 |
| N7 | M6 gate note: C-2 and the L3 allowlist mirror | §12 |
| N8 | T-AUTO-1 asserts `make env` never writes `MCP_AUTO_EXECUTE_ACTIONS` | §10 |
| N9 | `processed_at` only at END | §4.3 step 5 |
| N10 | append-only `pat_audit` | §2.2, §2.8 |
| N11 | `run_sop` stops after a review reason (M5a kept); skipped subtasks listed | §4.2 rule 2 |
| U-2 | test-pinned requirement; setting from the researcher in M5.4a | §9, §11.2 |
| **Round 2** | | |
| B-R2-1 | closures in `revalidate` only in check mode; rebuild mode and the R1-auto path route without a closure; `execute_actions` step 2 writes a closure only for a request; T-REV-6, T-RES-7 cases | §5 steps 0–1, §4.4 step 2, §11.3 |
| B-R2-2 | "Failing row contains" handled: row validated in code before INSERT; original exception never logged or chained; `log_error_verbosity=terse`; T-SEC-7/8 force NOT NULL (and CHECK) violations and scan API and Postgres logs | §2.6, §9, §11.2 U-2 |
| S-R2-1 | `busy` added to the code set as retryable; T-EXE-1 row | §4.4 step 4, §12, §11.3 |
| S-R2-2 | screen (b) dropped; names only; ERP destination/consignee screening stays M6.2 (D-SANCTIONS-b) | §6.1, §6.2, §11.1 Q-15 |
| S-R2-3 | four conflicts everywhere; table joined | §11.0, §12 |
| S-R2-4 | resume branch order stated, "superseded" first; T-RES-5 case | §4.3 step 3, §11.3 |
| N-R2-1 | `app_api` INSERT on `pat_audit` for `expired_on_use` | §2.2, §2.8 |
| N-R2-2 | worker column UPDATE on `tickets` without `assignee_id`; T-ROLE-1 | §2.8, §6.4 |
| N-R2-3 | actionable predicate in `packages/common`, approver gate in `packages/policy`; api never imports agent | §4.2 rule 3, §3.3 |
| N-R2-4 | check numbers 7 → 8 | §3.3, §3.4 |
| N-R2-5 | update guard tests `OLD.status`; takeover UPDATE in T-ROLE-3 | §2.3, §11.3 |
| N-R2-6 | `mcp` client logger pinned | §4.4 step 4 |
| N-R2-7 | `get_invoice` read before the effect transaction with a lease renewal | §4.7 |
| **Round 3** (PASS; notes) | | |
| R3-1 | rest-api.md event list gains `approval.approvers_widened`, `approval.key_invalidated`, `agent.not_actionable` (actor `system`) | §12, §5 step 0 |
| R3-2 | `ValidationError` (contains `input_value`) never logged; `MintFailed` from None; T-SEC-7(e) | §2.6 item 1 |
| R3-3 | `pat_audit`: trigger limits `app_api` to `expired_on_use`; one per PAT (partial unique + ON CONFLICT DO NOTHING, R-4c); T-ROLE-3 | §2.2 |
| R3-4 | `agent.risk` re-exports the gate moved to `policy.gate`; M5a property tests unchanged | §3.3 |
