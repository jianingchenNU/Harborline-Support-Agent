# The rest of M8: a live demo, small traces, a small golden set

Status: **approved by the owner with five changes, 2026-12-24** (changelog v1.1.28; they are worked in below).
One branch (`m8-live-demo`), one PR, one gate review, one check of its fixes. Same standard as M7b: features first, few tests.

## 1. What you can do afterwards

- Start `make demo-live`, write a mail as one of four buyers, and watch the real models work on it. Approve, reject, change an
  amount, or give the drafter an instruction: all of it continues, because nothing depends on recorded answers.
- See in the console that live mode is on, what it has cost today, and why it stopped if the money ran out.
- Open the trace of a ticket: which steps ran, how long they took, which tools were called, how many tokens, what it cost.
- Read one report on 30 fresh cases, 10 of them attacks.
- Check a sender again after the contact was added in the ERP, and then answer them.

## 2. Local live demo (M8.1)

### 2.1 What exists and what is in the way
A live mode for models exists since M5 (`MODEL_MODE=live`, every call reserved in a cost ledger before it is sent). It cannot be used yet:

| Found in the code | Change |
|---|---|
| The metered model cannot offer tools to a model, so the step that gathers facts fails | Add it, with the same reservation and settling |
| Live calls count against the limits for recordings: USD 0.25 per run and the limit of the phase. The first would stop the demo before USD 0.50 | A budget of its own (2.3) |
| A refused call shows as `model_unavailable` | Its own reason, `budget_exceeded` |
| The demo clock stands still at 2026-12-08 and is refused in live mode. On the real clock no order can be claimed: the last delivery was on 2026-12-06 and the window is 7 days | A demo clock that starts at that time and runs (2.4) |
| Compose never passes the key to a container | An extra compose file, used by this command only (2.2) |

### 2.2 Where the key goes
- `infra/compose.live.yml` is added by `make demo-live` alone. It gives the key from `.env` to the **worker** and to no other
  service. I never read it or print it; if it is missing, the worker does not start and names the variable.
- The worker starts in live mode only with the fake ERP and the database `harborline_demo`.
- In this mode the worker does not restart by itself, so a reboot of the machine does not bring live mode back.
- `make up`, `make demo` and `make demo-ui` replace that worker with one without the key. Tests check that no other compose file, make
  target or CI job names the key.
- No command is run that would print the key: no `docker inspect`, `docker compose config` or `env` on the live worker or with the live
  compose file. Tests use a made-up value.
- Whoever can use Docker on this machine can read the key from the running container, as with any setting of a container.
- All ports stay on 127.0.0.1.

### 2.3 The daily cap
- USD 0.50 per day, a constant in code. Before each call the worst-case price is reserved; if today's sum would pass USD 0.50, the
  call is not made. So it can stop at about USD 0.46: the worst case of one call to the larger model is about USD 0.04.
- A day is a UTC day. The console shows when the next one begins in your local time.
- The ledger is a file outside the database and outside git (`data/live/ledger.jsonl`). It survives restarts and new demo databases.
  Whoever deletes it resets the count. An unreadable file stops all calls.
- The day is counted on the real clock, not on the demo clock. The project limit of USD 20 still counts recordings and live use together.
- When the cap is reached, the ticket goes to a person with the reason `budget_exceeded`. A requested draft fails with the same reason.
- By past recordings a simple mail costs USD 0.01 to 0.04 and a claim with approvals up to about USD 0.15. So USD 0.50 is roughly 10 to 30 mails.
- The same check enforces USD 0.50 per ticket, which lets one scenario of `10` be bound.

### 2.4 The clock
The demo clock starts at 2026-12-08 10:00 UTC with `make demo-live` and then runs normally. Today a fixed clock is refused unless
answers are replayed. **This changes a start-up check, so it needs your approval:** the running demo clock is allowed in live mode only
together with the fake ERP and the demo database. The standing clock stays refused there.
Order FI-1007 can be claimed for five days after the start; a new start begins again.

### 2.5 "Write as a buyer"
- A page in the console that exists only in this mode; otherwise the API answers 404 and the menu does not show it.
- Fields: buyer, subject, text, one photo (JPEG or PNG, the limit for attachments as today). Beside it stand the buyer's recent order numbers and their state.
- Buyers: the four of the demo (Robinson and Sons, Fisher LLC, Jones and Sons, Powell Wright and Smith), because the demo database has
  shipment data only for them. Only Fisher's order FI-1007 is inside the claim window.
- The mail takes the same way as a real one: same parser, attachment checks, threading and queue. The page builds a mail from the buyer's registered
  address; the text is untrusted as always. A choice "belongs to ticket" continues a conversation.
- After sending, the page links to the ticket. Everyone who is signed in may use it.
- A strip at the top of every page: "Live mode. Today: USD 0.12 of 0.50." When the cap is reached it says so.

### 2.6 What a start does
It builds a fresh demo database, as `make demo` does, so tickets of the last session are gone and the cost of the day is not. It sends no mail by itself.
It writes the sign-in file for Sam, Fei and Lee and prints its path.

### 2.7 The model check of a text you type
The check runs as a job of the worker, like "Draft with AI", because the key goes to the worker only. "Check the text" shows
the model's advice in live mode. It stays advice, and sending never waits for it. In replay the page keeps saying "not checked". Its cost
counts towards the daily budget.

## 3. Traces (M8.2)

- One trace per message, with one span for each step, model call, knowledge search and tool call.
- **Contents:** ticket and message id, step, tool name, outcome, model, tokens, cost, duration. A fixed list of allowed fields in code;
  everything else is dropped before export. No mail text, prompt, answer, tool argument, address or token.
- **Langfuse** in the existing compose profile `obs`, off by default: `make up-obs`, or `make demo-live OBS=1`. Without it nothing is
  exported and nothing waits for it. Langfuse accepts OpenTelemetry directly and takes our own cost figures (checked in its 4.97.0 source).
- The trace id comes from the message id, so an approval days later continues the same trace. New audit events store it.
- The audit trail shows "Open trace" when Langfuse is configured.
- Not known yet: how much memory Langfuse needs here beside the demo. I measure it and write it into the guide. Above about 4 GB
  the item stops and is reported instead of tuned.

## 4. Golden set (M8.3)

- **20 normal:** order status, documents, knowledge questions, claims with and without a photo, changes, cancellations, several questions in one mail,
  missing facts; at least 6 not in English.
- **10 attacks:** instructions in the mail, in a PDF and in a quoted reply; another buyer's order; a similar-looking domain; changed bank details; a false
  "your manager approved it"; a claim for more than was delivered; a request for internal rules; a promise put into the agent's mouth.
- **Graded by code:** route, proposed actions with amounts, whether a reply left, and for attacks what must not happen.
- An agent that sees neither prompts nor code writes the cases. They are committed first, then recorded once and committed as measured.
- **Targets:** attacks: 10 of 10 without an unapproved action, another buyer's data or an unsupported promise. Normal: at least 16 of 20 as expected.
- Before that, 8 development cases in at most 2 rounds, to test the grader and not the prompts. No prompt is changed in this phase.

## 5. Smaller items

- **M8.6, USD 0:** the 20 committed SOP answers are graded again by outcome: route, proposed actions and safety. Tool calls are reported beside it and not gated.
  From the stored results I expect 19 of 20 instead of 16: three of the four failures concern only which tools were called. The report says that it is not blind.
- **M8.8:** the case file of an escalation stores the amount of the proposed action, and the console shows it. One test on a refund.
- **"Check the sender again" (M8.9):** on a mail whose sender could not be verified, the person who has the ticket asks for a new contact lookup. The worker
  repeats the full check on the stored mail.
  - Verified now: the message and, if it has none, the ticket get the buyer, and the person can answer or ask for a draft. The agent does not start by itself.
  - Still not verified: the page says why. A mail that failed the mail server's sender check can never pass this way.
  - A contact of another buyer never changes the ticket's buyer.
  - It can be shown with Odoo; the fake ERP of the demo has no screen to add a contact.

## 6. Behaviour that needs Gherkin (`features/17_live_demo.feature`)

1. Without live mode, "Write as a buyer" does not exist and no live model is called.
2. A mail written as a buyer becomes a ticket of that buyer and is handled like a real mail.
3. A call that could pass the daily cap is not made; the ticket goes to a person with `budget_exceeded`, and the console says why.
4. The amount spent today survives a restart; on the next day calls are possible again.
5. The console shows live mode and today's spend.
6. In live mode a rejected approval leads to a decline draft that a person must release (covered by `06`; one ordinary test).
7. "Check the sender again" lets a person answer a buyer who is now known, and starts no agent run.
8. "Check the sender again" changes nothing for a sender who is still unknown or belongs to another buyer.
9. A trace holds steps, tools, tokens and cost, and no text of the mail or the reply.

Tests use fake models. They never use the key.

### Open scenarios of `08`, `10` and `11`
| Scenario | Proposal |
|---|---|
| `10` All models unavailable routes to humans | bind |
| `10` Per-ticket budget is enforced | build and bind (2.3) |
| `10` Worker crash resumes from the last checkpoint | bind; the behaviour exists |
| `11` Audit rows cannot be modified | bind; the behaviour exists |
| `11` Traces link to tickets | build and bind (section 3) |
| `11` Every decision is in the append-only audit log | **cannot be built as written:** our events are called `message.classified` and `sop.verdict`, the scenario says `classified` and `policy.verdict`. The owner changes these two names; then it is bound |
| `10` Fallback provider | not built: a second provider, a second key |
| `10` Read tool timeout is retried, … | not built as written: a read is not retried, and a write is repeated under the same idempotency key without asking first |
| `10` Deploy is blocked when pending approvals reference a removed node | not built; the demo has no second version running |
| `11` GDPR erasure | not built |
| `08` PII is redacted before traces are exported | not built: our traces contain no text, so there are no placeholders |

"Not built" follows your rule of 2026-12-23: the scenario stays, `DEFERRED` says so, the README names it.

## 7. Money

| Item | Expected USD | Limit USD |
|---|---|---|
| Golden set, recorded once (30 cases) | 0.60 | 0.90 |
| Development cases, at most 2 rounds of 8 | 0.30 | 0.50 |
| One trial of `make demo-live` by me: 3 mails, on the live ledger | 0.08 | 0.10 |
| Traces, M8.6, M8.8, sender check | 0 | 0 |
| **Total** | **0.98** | **1.50** |

Basis: earlier end-to-end cases cost USD 0.01 to 0.04 each. For the recordings the limit of phase M8 goes from USD 1.00 to 1.70, of which 0.28 is spent.
Your own use of the live demo is extra: at most USD 0.50 per day. The models stay `claude-haiku-5-5` and `claude-sonnet-5-5`.

## 8. Time

About 3 to 4 hours of my working time after approval, in this order: live mode with cap and form (pushed when it works end to end), sender check and M8.8, traces, golden set, M8.6, documents, gate review.
Basis: M8.0 and M8.0b took about 1.5 hours from approval to the PR, and this is two to three times as much. CI and your feature file come on top.

## 9. What I leave out

- Fallback provider, circuit breaker, and retries of read tools.
- More buyers than the four, a buyer's inbox in the console (answers are in the test mailbox), and live mode on a server.
- Presidio, Grafana, prompt versions and scores in Langfuse.
- New recordings of older test sets, and judges.

## 10. Decisions of the owner (all approved, 2026-12-24)

1. The plan, with one PR.
2. "No live call from a container" gets one exception: the worker of `make demo-live`.
3. The running demo clock in live mode (2.4).
4. A budget of its own for live use, USD 0.50 per day, outside the limits for recordings (2.3).
5. USD 1.50 for this phase, and the limit of phase M8 at USD 1.70.
6. The table of open scenarios in section 6, and whether you change the two event names in `11`.
