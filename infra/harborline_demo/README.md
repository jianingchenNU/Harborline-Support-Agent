# Harborline interactive mail demo

This directory contains the optional Gmail integration for the interactive demo.
It was developed against the application images built from
[`c2bad6e`](https://github.com/jianingchenNU/Harborline-Support-Agent/commit/c2bad6ed88ec2d85cab0cbba5b88b5094278797e).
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
3. The worker uses the existing AI and synthetic ERP. The order hook checks the
   buyer and looks up the order before asking for tracking. The worker's own SMTP
   target is Mailpit. Only the listener communicates with Gmail.
4. For eligible low-risk mail the listener screens the current draft. It can send a
   shorter shipping summary. For eligible reviews, Sam can take the ticket, request
   a suggestion and edit it. Preview is optional. Explicit submission reuses a valid
   five-minute check or checks the current body again. Financial actions stay disabled.
5. The listener verifies the original envelope and prior sent copies before a manual
   submission. The receipt ledger stores the body Gmail accepted. The console uses
   this ledger for Messages and labels internal drafts separately. SMTP acceptance
   cannot prove inbox placement. An uncertain submission is never retried automatically.
   Sam's confirmed reply ends the demo conversation.

## Offline checks

Run from the repository root with Python 3.12 or 3.13. The tests use temporary SQLite
databases, synthetic messages and model responses, and a local SMTP capture object.

```sh
python -B -m unittest discover -s infra/harborline_demo -p 'test_*.py'
```

The `test_gap_*` tests reproduce known behavior. A passing test with this prefix
means the defect is still reproducible. Change the expected outcome together with
each fix. The other tests cover message correlation, scoped lookups, takeover,
edits, long Unicode bodies, send claims, receipts, recovery and source rendering.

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
An existing isolated demo stack must supply the following dependencies.

| Component | Runtime contract |
| --- | --- |
| Gateway | Mount the gateway directory at `/extra`, run `gateway:app` on internal port 8080 and supply `/state`, `/tokens.json` and `/pair`. Only this service holds the two role tokens. |
| Address issuer | Serve `web:app` on the internal live network with `/bridge` and the read-only switch. |
| Listener | Run one `mail_service.py` with the private and interactive demo backends, separate read-only listener DSNs, webhook secrets, clock offsets, `/run/keys/live.json`, `/run/paired.json`, `/data`, `/bridge` and `/switch`. |
| Worker | Run `demo_worker.py` with `/order_context.py`, the model secret mounted at `/run/interactive/model`, shared cost ledger, fake ERP, Mailpit and the dedicated interactive database. Keep the existing demo clock offset. |
| Role provisioning | `auth.py` checks the marked interactive database and accepts two role-token digests on standard input. Provisioning can revoke existing demo tokens. Run status checks before any change. |
| Proxy | Insert `routes.caddy` in the interactive site's block before the default handlers, replacing the generic body cap. The larger cap applies only to the two reply routes with matching headers. The gateway still authenticates every request. |

The listener's `/data/pair` and gateway's `/pair` must share one private writable
directory. On initial setup only, initialize the exchange with `pair.init()` in
the listener environment. Start the listener before the gateway so its remaining
tables exist. Check health before enabling the listener and pair switches. Preserve
the claim database, cursor, receipt ledger and budget across updates. Never recreate
a missing live database on restart.

## Review findings

- Two quick replies to one parent can advance the inbox cursor past the second
  message. Inline text below quoted lines can also be lost. Persist pending mail
  before advancing the cursor and hold ambiguous threads for review.
- Input redaction can remove dates and order references or mistake durations for a
  new order. The word “human” can trigger the credential filter. Classify the type of
  identifier before redaction and keep ambiguous orders out of automatic replies.
- A previous shipping summary can override a contradictory current draft.
  Trust fresh scoped facts for shipping state. Use prior replies only to establish
  what the buyer was actually told.
- The core classifier reads internal sent drafts, while the buyer may receive a
  shorter version. The on-demand drafter receives the latest message and retrieved
  facts. These paths do not share the console's complete Gmail receipt history.
- A resolved internal ticket can still have an undelivered Gmail reply and no
  eligible takeover. Review eligibility, visitor expiry and the receipt lifetime
  are separate. An interrupted queued confirmation can require recovery.
- Shipping dates use the seeded business clock. Mail timestamps use real UTC.
  Display the business date alongside the estimate before treating it as current.
- The listener counts reservations per real sender. The worker also limits replies
  per simulated buyer. Multiple visitors can therefore share the inner allowance.
  A manual sentence such as “Your order has been sent.” may trip the financial filter.
