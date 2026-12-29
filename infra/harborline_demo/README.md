# Harborline interactive mail demo

This directory contains the optional Gmail integration for the interactive demo.
It targets the application images built from commit `c2bad6e`.
The recorded demo and its default launch commands stay unchanged. The order data,
ERP and staff identities are simulated. A configured installation can deliver real email.

## Where a message goes

1. A visitor signs in at `/experience/`. The gateway binds a workspace to a browser
   session. `Write as a buyer` creates simulated mail. `/experience/email` issues a
   temporary plus address for an actual message from the visitor's mailbox.
2. A single listener validates the sender and envelope, strips quoted text, reserves
   the inbound message and submits a sanitized message to the isolated API. A direct
   follow-up must match the verified sender, normalized subject, alias and latest
   delivered parent. The internal API receives its own deterministic message IDs.
   If more questions arrive while a reply to that parent is still being prepared,
   the listener records the questions in order and holds them for one review.
   Sam replies to the last question. A later reply to an obsolete parent is excluded.
3. The worker uses the existing AI and synthetic ERP. The order hook checks the
   buyer and looks up the order before asking for tracking. Versioned guidance
   helps distinguish a customer's writing preferences from attempts to control
   the classifier. A flagged message still stops automatic delivery. The worker's own SMTP
   target is Mailpit. Only the listener communicates with Gmail.
4. For eligible low-risk mail the listener reads a restricted projection of the
   **current** ERP tool results and renders a fixed customer-facing reply. It never
   parses a draft, prior reply or customer assertion for proof of shipment.
   For eligible reviews, Sam can take the ticket, request a suggestion and edit it.
   Preview is optional. Submission checks the exact current text and refreshes
   the evidence even after a successful preview. Financial actions stay disabled.
5. The listener verifies the original envelope and prior sent copies before a manual
   submission. The receipt ledger stores the body Gmail accepted. The console uses
   this ledger for Messages and labels internal drafts separately. SMTP acceptance
   cannot prove inbox placement. An uncertain submission is never retried automatically.
   Sam's confirmed reply ends the demo conversation.

## How automatic replies use ERP evidence

Both the interactive mailbox and the single-use address use the same decision.
The original worker still classifies each message, checks policy and drafts a
simulated reply. A flagged input, unverified sender, missing approval, unsupported
intent, unsafe draft verdict or incomplete simulated delivery cannot reach Gmail.
The listener also checks the inbound text and the current outbound record.

The worker stores successful tool results in `reply_drafts.facts`. In each demo
database, `order_view.sql` defines a security-barrier view keyed by ticket,
inbound message and final draft. It checks the configured buyer, PO and sales
order together. Only the PO, match and version-presence flags, status and
selected event fields leave the view. There is no access to the raw facts,
internal order number, prices, consignee or generated prose through this view.

| Evidence | Automatic outcome |
| --- | --- |
| SHIPPED with an actual departure | Confirm dispatch. |
| Arrival question for a dispatched order with only a planned or estimated arrival | Explain that the date is still unconfirmed. Omit the simulated date. |
| ARRIVED with actual arrival at destination | Confirm arrival at the destination port. |
| DELIVERED with actual arrival and subsequent gate-out at destination | Confirm delivery. |
| Verified delivery, damage intent and an approved request for clarification | Ask which item was damaged and how. Make no offer or payment commitment. |
| Missing, mismatched, conflicting or unsupported data | Hold the message for staff with a specific reason. |

When tracking is present, its status, ports, events and ETA have to agree with
the order milestones. The listener rechecks the current row before claiming a
send. A past Gmail receipt only identifies the thread. It cannot authorize a
new answer. Two simulated orders are configured. The same buyer and order
mapping must be used in the view and both demo stacks.

## Interview configuration

- A workspace lasts four hours. Each connected email address accepts up to 20
  messages within two hours. Wait for a reply before continuing that thread.
  The separate `/live/` page issues a single-use address valid for two hours.
- Both inboxes share 30 messages per real sender and 100 total per rolling 24 hours.
  The worker's independent limit is 100 replies per simulated buyer per 24 hours.
  Each client can hold 24 unexpired addresses. The gateway allows 30 simulated
  messages and 120 AI actions per network per hour.
- The two APIs and workers require `BUDGET_USD_PER_TICKET=2.00`. Both stacks share
  the existing live ledger. At the project's built-in rates, the caps are $2 per
  ticket, $10 per UTC day and $20 for the project including the evaluation baseline.
  Only the daily limit resets at midnight UTC. Reaching any cap can stop new calls.
  Keep the same ledger and baseline across restarts. The figures are estimates.
- Unambiguous order numbers, dates and durations survive input screening. Ambiguous
  references cannot borrow an earlier order. Conflicting shipping evidence blocks
  an automatic summary. A request for a person goes to review.

## Offline checks

Run from the repository root with Python 3.12 or 3.13. The tests use temporary SQLite
databases, synthetic messages and model responses, and a local SMTP capture object.

```sh
python -B -m unittest discover -s infra/harborline_demo -p 'test_*.py'
```

The CI test job runs this suite separately from the core pytest tests. It covers
message correlation, scoped lookups, takeover, edits, long Unicode bodies, send
claims, receipts, recovery and source rendering. The shipping fixtures include
both the initial status request and a follow-up after a listener restart.

For the optional PostgreSQL contract test, use the repository Python environment
and the locally available `pgvector/pgvector:1.0.0-pg17` image. It starts a
disposable, network-isolated instance with synthetic rows and exercises the
listener's restricted database role. It makes no connection to a running stack.

```sh
uv run --frozen python -B infra/harborline_demo/check_order_view.py
```

## When Gmail holds an answer

The internal ticket can be resolved after a simulated delivery to Mailpit. The
actual send decision depends on the latest Gmail receipt. If a verified buyer
is still waiting after an eligible hold, Sam can take that ticket, write a new
reply, check it and submit it once. This does not release an internal draft.
The review page and the submission endpoint use the same eligibility checks.
The listener verifies the original inbound messages, prior Gmail replies and
ticket again before submitting a manual reply.

### How Sam's replies get current facts

The interactive worker resolves the latest inbound on the assigned ticket and
verifies the takeover. `manual_order.py` checks the chain of verified contacts,
internal envelope IDs, agent records and delivery evidence. It keeps only one
consistent purchase and sales order pair. The buyer's words and prior replies
cannot supply that pair. A standalone HUMAN request without an established order
can still receive a general reply. It supplies no shipping facts.

`manual_erp.py` calls only `get_order` and `get_shipment_tracking` through the
existing buyer-scoped commerce MCP client. The same milestone checks used for
automatic mail distinguish actual events from plans and estimates. The worker
passes the public PO and current shipment facts to the original text guard.
It discards stale tool and derived facts, including those from draft suggestions.
It withholds names, prices, dates and internal identifiers. A failed refresh or
conflict stops the check. The worker and gateway check the ticket again before
the listener can deliver a reply. A successful preview cannot authorize a send.

`stage.py` includes the three manual modules in the existing read-only worker
script. Only the interactive worker installs the hooks. The listener still uses
its restricted view and the API has no new database or tool privileges.

Keep the original workspace and address open for this step. Starting a new
address ends manual access to the previous one. A known or uncertain send,
missing buyer evidence, an expired window, a pending approval, an escalation
or conflicting messages can still prevent delivery. Never retry an uncertain
send without checking the mailbox.

## Deployment boundary

This is a source snapshot of the running components. The previous VPS updates used
SSH and mounted files on pinned images. The repository's image release workflow
does not deploy this directory. Machine-specific installers, real addresses,
per-ticket repairs, mail contents, credentials, tokens, databases and logs are excluded.
The templates use a placeholder origin and mailbox. Mailbox authentication is disabled
in the unrendered source.

`stage.py` renders per-service files into a **new** local directory outside this
source tree. It accepts a hostname and the normalized Gmail username, without a
domain, dots or plus tag. Never pass a password or API key to this script.

```sh
python infra/harborline_demo/stage.py /tmp/harborline-stage --host support.example --mailbox samplemailbox
```

The example only prepares files. Keep the resulting directory outside Git.
Before starting a V4 listener, install the separate `order_view.sql` in **both**
isolated demo databases as the database administrator. Grant the existing
`app_listener` role SELECT on `app.demo_mail_order_v4` only for this new object.
Retain its existing column-specific access. Never grant it direct access to
`reply_drafts.facts`. A rollback restores the old listener before retiring the
views. The Windows installer also verifies the prior release and view ownership.

An existing isolated demo stack must supply the following dependencies.

| Component | Runtime contract |
| --- | --- |
| Gateway | Mount the gateway directory at `/extra`, run `gateway:app` on internal port 8080 and supply `/state`, `/tokens.json` and `/pair`. Only this service holds the two role tokens. |
| Address issuer | Serve `web:app` on the internal live network with `/bridge` and the read-only switch. |
| Listener | Run one `mail_service.py` with the private and interactive demo backends, separate read-only listener DSNs, webhook secrets, clock offsets, `/run/keys/live.json`, `/run/paired.json`, `/data`, `/bridge` and `/switch`. |
| Interactive stack | Run `demo_api.py` and `demo_worker.py` on their respective images. Mount `/order_context.py` for the worker and its model secret at `/run/interactive/model`. Keep the demo clock offset. |
| Private stack | Use `private_api.py` and `private_worker.py` with the separate private database. The private worker reads its key at `/run/private/model`. |
| Both stacks | Use the existing shared `/srv/harborline/live/ledger.jsonl`, fake ERP and Mailpit. Keep the API model key unset. Expose only the authenticated gateway, never the API ports. |
| Role provisioning | `auth.py` checks the marked interactive database and accepts two role-token digests on standard input. Provisioning can revoke existing demo tokens. Run status checks before any change. |
| Proxy | Insert `routes.caddy` in the interactive site's block before the default handlers, replacing the generic body cap. The larger cap applies only to the two reply routes with matching headers. The gateway still authenticates every request. |

The listener's `/data/pair` and gateway's `/pair` must share one private writable
directory. On initial setup only, initialize the exchange with `pair.init()` in
the listener environment. Start the listener before the gateway so its remaining
tables exist. Check health before enabling the listener and pair switches. Preserve
the claim database, cursor, receipt ledger and budget across updates. Never recreate
a missing live database on restart.

## Remaining limitations

- Text below explicit quoted lines goes to review. Unmarked forwarded histories
  and older parents are unsupported. Wait for a reply before continuing.
- The core classifier reads internal sent drafts, while the buyer may receive a
  fixed ERP summary. The on-demand drafter receives the latest message and retrieved
  facts. These paths do not share the console's complete Gmail receipt history.
- An interrupted queued confirmation can require recovery. The listener will
  never resend an earlier confirmation automatically.
- Shipping dates use the seeded business clock. Mail timestamps use real UTC.
  Display the business date alongside the estimate before treating it as current.
- The listener counts reservations per real sender. The worker also limits replies
  per simulated buyer. Multiple visitors can therefore share the inner allowance.
