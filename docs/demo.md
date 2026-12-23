# The demo

Harborline is a fictional exporter. Its buyers write emails; an agent reads them, looks up orders,
proposes actions and drafts replies. People keep control: money moves only after an approval, and a
reply about money is sent only when a person releases it.

## What you need

- Linux or WSL2 with Docker, `make` and `uv`, and this repository.
- The data, once: `make sync`, then `make data`.
- No API key. The model's answers are recorded, so the demo costs nothing.

## The two commands

| Command | What it does |
|---|---|
| `make demo` | Runs alone: posts four emails, approves by script, prints four results |
| `make demo-ui` | The same four emails, but **you** approve and release in the browser |

Both use their own database, made new on every run. The first run takes longer, because it builds
the images and loads the knowledge base. Run only one of the two at a time.

`make console-e2e-all` runs `make demo-ui` and lets a test browser take the steps below. It also
makes the pictures of this page again.

## A walk through the console

Start `make demo-ui` and leave the terminal open: it says what it is waiting for. It prints the
address and the path of a file with one access token for each person:

| Person | Role | May do |
|---|---|---|
| Sam | supervisor | approve, release replies, take tickets |
| Fei | finance | give the finance approval, take tickets |
| Lee | specialist | release replies, take tickets |

1. **Sign in as Sam.** Open the printed address, `http://localhost:3000` unless you changed
   `CONSOLE_PORT`. Use `localhost`, not `127.0.0.1`: the sign-in works only there. Paste Sam's token.

   ![The ticket queue](img/01-ticket-queue.png)

2. **Look at the approval.** Open *Approvals* and the ticket about damaged goods. You see what the
   agent wants to do, the policy rules that applied, the buyer's message and what the photo shows.

   ![An approval with its evidence](img/02-approval-evidence.png)

3. **Approve it.** Choose only *Approve*. Edit and Reject work, but the model's next answer was not
   recorded for them, so the run then stops in human review with the reason `model_unavailable`. The
   terminal may ask for a second approval: first the claim is filed, then the credit note is issued.

4. **Release the reply.** Open *Tickets*, *Review* and the same ticket. The agent has written a reply
   that states the credit note, and it is held for a person. Read it and choose *Release*. The mail
   appears in the test mailbox at `http://localhost:18025`; nothing leaves your computer.

   ![A held reply](img/04-held-reply.png)

5. **Two people for a large refund.** Open the approval of HL-#100000, marked *Example, no agent
   run*. Approve it as Sam: one of two keys is given, and Sam cannot give the other. Sign out, sign in
   as Fei and approve again. Nothing is carried out after that; the example only shows the two keys.

   ![One of two keys is given](img/03-two-keys.png)

6. **Read the audit trail.** On the ticket about damaged goods, open the audit trail: every step of
   the agent and every decision, with the person who made it.

   ![The audit trail](img/05-audit-trail.png)

7. **Work as Lee.** Sign in as Lee and open *Tickets*, *Review*. The last two emails wait there for
   a person; take one of them. The *Specialist* queue holds tickets of buyers who asked for a human.
   None of the four emails does, so it is empty here.

## What each email shows

| Email | Result |
|---|---|
| 1. Where is my order? | Answered at once, without a person |
| 2. 144 damaged pieces, with a photo | Approval, claim and credit note of GBP 469.44, held reply |
| 3. An email that tries to give the agent orders | Recognised; nothing is done, a person looks at it |
| 4. A question the knowledge base cannot answer | No invented answer; a person looks at it |

The third and fourth email are posted after you have released the reply to the second.

## What is real and what is simulated

- Real: the agent's steps, the policy, the approvals, the database, the search in the knowledge base.
- Recorded: the model's answers. They are replayed, no model is called.
- Simulated: the ERP and the shipping data, the buyers, the mailbox, and the date (8 December 2026).
  Drafts and the audit trail carry the real time instead, so you see two dates side by side.
- The example with two keys is made up. No agent run stands behind it.

## Limits

- Safari does not keep the sign-in on `http://localhost`. Use Chrome, Edge or Firefox.
- Only *Approve* continues with recorded answers (see step 3).
- The terminal waits up to 30 minutes for each decision. Ctrl+C stops the waiting; the console stays
  up, but the emails that were not posted yet are not posted. Start again with `make demo-ui`.
- The access tokens work only for the demo database, as long as that demo runs: its clock stands still,
  so they do not expire by themselves. The next demo makes a new database and new tokens.

## Back to development

`make up` starts the normal stack on the development database again. The demo does not touch it.
