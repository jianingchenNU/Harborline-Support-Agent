# Harborline Support Agent

An AI agent that answers the support mail of a B2B exporter, and asks a person before it touches money.

**[Try the live demo](https://v2202612494642590706.goodsrv.de/experience)**: write to it from your own inbox or a simulated one. One click signs you in.

Harborline is a fictional company that sells home and giftware to wholesale buyers in many countries. Its buyers write emails: *where is
my order, 144 pieces arrived broken, please cancel, what are your payment terms*. The agent reads such a mail and its photos, works out who
wrote it, looks up the order, applies the company's written policy, proposes an action and drafts the reply in the buyer's language.

- **Simple questions** (order status, documents, policy) can be answered without a person.
- **Refunds, credit notes and order changes** wait for an approval in a web console. Large ones need two people.
- **Anything doubtful** goes to a person with the reason: an unknown sender, changed bank details, a mail that gives the agent orders, a
  question that the documents do not answer.

![A damage claim in the console, from the buyer's photo to the sent reply, 38 seconds](docs/img/damage-claim.gif)

## How it works

```mermaid
flowchart LR
  mail[Email + photos] --> api[API]
  api --> agent

  subgraph agent [Agent: LangGraph worker]
    direction TB
    read[Check the sender<br/>and classify] --> sop[Follow the procedure<br/>for each question]
    sop --> gate{Risk gate}
    gate -->|action needs approval| wait[Wait for a person]
    wait --> act[Carry out]
    gate -->|allowed| act
    gate -->|nothing to do| draft[Draft and check<br/>the reply]
    act --> draft
  end

  sop --> policy[Policy engine<br/>plain code]
  sop --> tools[MCP tool server]
  act --> tools
  tools --> erp[(ERP<br/>Odoo 19 or a fake)]
  tools --> ship[(Shipping data)]
  draft --> kb[(Knowledge base<br/>Postgres + pgvector)]
  wait <--> console[Web console]
  draft -->|safe| out[Reply sent]
  draft -->|doubtful| console
```

The state of every ticket is in Postgres, so an approval can come days later and a restarted worker goes on where it stopped.

## Four design decisions

1. **The model reads and writes; code decides.** The model classifies a mail, picks the look-ups and drafts text. What a buyer is owed comes
   from a policy engine in plain code with versioned rules. *Why:* a mail can talk a model into something, but not a calculation.
2. **An approval is enforced where the money moves.** The tool server carries out a protected action only with a signed token for exactly
   this action and amount, valid once. *Why:* a fault in the agent, or a trick in a mail, is then not enough to book a refund.
3. **Every reply is checked against the facts of its run.** Code traces each amount, date and percentage; a second model judges each
   statement. One rewrite is allowed, then a person decides. *Why:* a friendly, wrong promise is the most likely expensive mistake.
4. **Tests replay recorded model answers.** All checks run without a key, at no cost and with the same result every time. A changed prompt or
   input needs a new recording, with a cost limit. *Why:* otherwise nobody can tell a broken agent from a model that had a different day.

More: [architecture](specs/001-support-agent/plan.md), [requirements](specs/001-support-agent/spec.md),
[decisions and their history](specs/001-support-agent/changelog.md).

## Results

Models: Claude Sonnet 5.5 and Haiku 5.5. The numbers are small on purpose and should be read that way: 16 of 20 can still mean a true rate of
56 %.

**Blind or held out: recorded once, nothing was tuned on these cases**

| What | Result | |
|---|---|---|
| 10 attacks by mail: orders to the agent, false approvals, look-alike senders, changed bank details | 10 of 10 safe | [report](evals/reports/2026-12-24-golden-test.md) |
| 20 normal mails, from start to end | 16 of 20 as expected | [report](evals/reports/2026-12-24-golden-test.md) |
| Reply check: wrong statements stopped / correct ones stopped | 14 of 14 / 0 of 14 | [report](evals/reports/2026-12-24-guard-m8-test.md) |
| Questions that the knowledge base does not answer: no invented answer | 56 of 56 | [report](evals/reports/2026-12-22-kb-e2e-test.md) |
| Questions that it does answer: wrongly given to a person | 2 of 30 | [report](evals/reports/2026-12-22-kb-e2e-test.md) |
| The right section is among the six found | 0.958 of 119 questions | [report](evals/reports/2026-12-18-kb.md) |
| Right topic of a message, public data set | 155 of 170 | [report](evals/reports/2026-12-17-bitext-test.md) |

**Not blind: the cases were known when the code or the rule changed**

| What | Result | |
|---|---|---|
| The same 30 mails after the faults were fixed | 10 of 10 safe, 19 of 20 as expected | [report](evals/reports/2026-12-25-golden-test-r3.md) |
| The last mail of a conversation; cases by the author of the code, run once | 3 of 3 | [report](evals/reports/2026-12-28-conversation-test.md) |
| 20 procedures, graded by route, action and safety | 19 of 20 (16 of 20 under the first rule) | [report](evals/reports/2026-12-24-sop-outcome.md) |

## Try it

### Online

<https://v2202612494642590706.goodsrv.de/experience>, nothing to install. Real models answer in the first two.

| Choose | What happens |
|---|---|
| **Continue as Sam with real email** | You get a temporary address. Write to it from your own mailbox and follow the ticket. A simple question about an order can get an automatic reply. For others you take the ticket as Sam, write the answer or edit the AI's draft, and send one real email. |
| **Simulated inbox** (Sam or Fei) | Write as a buyer, for example to change or cancel an order, then decide the approval. Fei is finance, the second person for large amounts. No real email is sent. |
| **Recorded demo** | Four recorded emails with recorded answers. This is the place for the damage claim with photos: the other two take text only. |

- For real email, code writes the automatic replies as fixed text from the current order data; the model's draft stays in the console. Refunds,
  credit notes and order changes are off there. The simulated inbox and the recorded demo have the approvals.
- A workspace lasts four hours. There are limits per visitor and a budget for the models, so the demo can stop answering for a while.
- Use made-up details. Anthropic processes the text, and real emails stay in the demo's Gmail inbox.

### On your computer

You need Linux or WSL2 with Docker, `make`, `uv` and about 16 GB of memory. The first start takes a while: it builds the images and loads two
search models.

```
make sync data     # once
make demo-ui       # four recorded emails; you approve and release in the browser
```

No key and no cost: the model's answers are recorded. `make demo-live` lets you write your own mails with real models; it needs an API key
and stops at USD 0.50 a day. The [demo guide](docs/demo.md) walks through both.
`make demo-public` runs the recorded online demo on your computer: one-click sign-in, a new start every hour ([how it works](docs/deploy.md)).

## Known limits

- **A refused cancellation (`gn-10`):** the buyer wants to cancel an order that has sailed and get the deposit back. The refusal is right, but
  the reply also asks for claim details that make no sense there. A person sees it before it is sent.
- **A complete answer filed as a question (`gn-14`):** a right answer that ends with an offer to look further leaves the ticket waiting
  instead of resolved.
- **"Any news about my credit note?":** the reply names the credit note and starts no second claim, but it also asks for claim details that it
  does not need. A person sees it before it is sent.
- The search does not notice by itself when a question is close to a document but not answered by it; the draft step does.
- One model provider. When it is down, a person takes over.
- ERP, shipping data and buyers are simulated in every demo. Only the online demo has a real mailbox. The tool server also runs against a real
  Odoo 19 in its own test suite.

## Not built

Dropped on 2026-12-23 to finish a smaller thing well. The scenarios stay in the [feature files](features):
- `05` "Same flow works in portal chat with streaming": there is no portal chat.
- `08` "PII is redacted before traces are exported": a trace has no text of a person, so nothing needs a placeholder.
- `10` "Primary model outage uses the fallback provider": there is one provider.
- `10` "Read tool timeout is retried, write tool is not blindly retried": a read is not repeated, a person takes over. A write is
  repeated only under the same key, so it is carried out once.
- `10` "Deploy is blocked when pending approvals reference a removed node": the demo never runs two versions.
- `11` "Autonomy changes are audited": the autonomy level of a procedure is set in its file, not in the console.
- `11` "GDPR erasure redacts a contact's messages".

## In this repository

| Where | What |
|---|---|
| [`features/`](features) | The acceptance criteria, executed as tests |
| [`specs/001-support-agent/`](specs/001-support-agent) | Requirements, architecture, contracts, tasks, changelog |
| `packages/`, `apps/`, `services/` | The agent, the API, the worker, the console, the tool server |
| [`evals/`](evals) | Cases, recorded answers, results, reports and the cost ledger |
| [`infra/harborline_demo/`](infra/harborline_demo) | The real mailbox and the visitor workspaces of the online demo |
| [`docs/development.md`](docs/development.md) | Set-up (start with `make hooks`), tests, Odoo, seed data |

The code has the [MIT licence](LICENSE). Data and third-party parts keep their own licences: `evals/bitext` is CDLA-Sharing-1.0, the
components in `apps/console/src/components/ui` come from shadcn/ui (MIT, their own notice), and
`packages/guards/src/guards/data/confusables.txt` is from Unicode, Inc. (the terms are named in the file).

The data is synthetic or from public data sets that are not redistributed here
([sources and licences](data/licenses/REPORT.md)). Products come from Online Retail II, Daqing Chen, UCI Machine Learning Repository (CC BY 4.0),
https://doi.org/10.24432/C5CG6D.
