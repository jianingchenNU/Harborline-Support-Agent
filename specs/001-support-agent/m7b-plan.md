# M7b: people finish the work in the console

Approved by the owner on 2026-12-23 in this form (changelog v1.1.25). No model call, no recording, USD 0.

## Features, in this order
| Task | Feature |
|---|---|
| M7b.1 | **Photos.** The buyer's images on the approval page and the ticket page, larger on click, the model's description beside them, labelled as made by a model. Served by the API to a signed-in user; type taken from the content (JPEG, PNG, GIF, WebP); never a quarantined file, never a storage address. |
| M7b.2 | **Edit before sending**, at the release of a held reply and at the last approval. At step 1 of a claim the page says that the reply can be changed at the last step, and the API refuses a text there, because the agent writes a new draft for step 2. Both texts are kept; the audit trail names the person. An edited AI draft keeps its signature with the AI sentence. |
| M7b.3 | **Own reply** by the owner of a taken ticket, also where the agent declined to answer. It uses the existing send path (claim, then send), goes to the registered contact's address only, is signed "Harborline Customer Support" and does not say that an AI wrote it. The compliance or admin owner of an escalated ticket may send one too. |
| M7b.4 | **Close ticket**, with a reason. The dialog says that a later mail opens a new ticket, which the agent works on again. |
| M7b.5 | **"Mine"**: the tickets a person has taken, marked where the buyer wrote again. |
| M7b.6 | **Texts:** what an approval does and whether money moves; what taking a resolved ticket really does; `human_requested` first, the older reason still visible. |
| M7b.7 | **`make demo-ui`:** see the photo, edit the reply of email 2 before the release, answer emails 3 and 4 by hand after taking them. `docs/demo.md` and the screenshots. |

## Checks on a person's text
One rule for all three places; it replaces the M6 rule for approvers' texts (change F).

| Finding | Effect |
|---|---|
| In a sentence that promises something: an amount or percentage that is not authorised | blocks |
| The same amount, on a reply without a proposed or executed action | a supervisor or finance user may confirm it, up to USD 2,000 equivalent for the whole reply (owner decision 2026-12-24); the event records who and how much |
| Another party's data, internal data, an empty text | blocks |
| Amounts, percentages and dates everywhere else | warning |
| The model check | advisory; without an answer the page says "not checked" |

What a promising sentence is, is decided by the frozen number reader; its rules do not change. A person's reply
does not fall under the limit of 3 in 24 hours, but counts towards the agent's.

## Not in M7b
To M8.9, today's behaviour stays: "Check the sender again", the matched sanctions entry, `newer_message` after an
answered mail, two held replies on one ticket. AI drafts on request are M8.0b.

## How it is built
- One agent writes a feature and its tests in one commit: the scenarios of `features/15_console_replies.feature`,
  the normal path and one or two likely mistakes, on the existing test environments. No generated combinations,
  property, race, crash or clock tests. Rare cases go into the short list in tasks.md, neither built nor tested.
- Four things must have a test: a double click sends one mail; the mail goes only to the registered address; an
  unapproved promise is refused; another customer's data is refused.
- One gate review at the end, then one check of the fixes. Blocking only: one of those four broken, a feature
  above that does not work, a signed-out person getting data, or an existing test weakened.
- Two tracks in own worktrees: replies (M7b.2 to M7b.4) and reading (M7b.1, M7b.5, M7b.6); then the demo.
