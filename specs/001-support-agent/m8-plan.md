# M8.0 and M8.0b: the model checks statements, and a person can ask for a draft

Status: **approved by the owner with five changes, 2026-12-23** (changelog v1.1.27; they are worked in below).
One branch (`m8-model-check`), one PR, one gate review, one check of its fixes.

## 1. What changes for the people who use it

- **Agent replies.** Today code reads numbers in seven languages and a model checks only what the draft cites.
  Then the model gets the facts and judges every statement about money, discounts, dates and actions.
  An unsupported statement holds the reply.
- **A person's text.** Code still refuses "We will refund EUR 500.00." when nobody approved it. The model's opinion
  is shown and never blocks.
- **A taken ticket.** "Draft with AI" writes a draft into the reply field. The person edits it and sends it.

## 2. M8.0: the model check

### 2.1 How it works
1. **Input:** only the paragraphs the model wrote, plus all facts of the run: verdicts, executed actions, tool results,
   facts computed by code, and the KB texts the draft cites. Each fact has an id, and a tool result keeps the order it belongs to. The sentences
   that code writes (the decline sentence, the signature) are left out; they caused false holds in M6 (`rp-d04`, `rp-d10`).
2. **Output:** one entry per statement: the quote, its kind (money, discount, date, action, other), the id of the fact,
   and supported or not. Tone problems are a separate list.
3. **Code decides:** it holds the reply when a statement is unsupported, names a fact id that does not exist, or has a
   tone problem. An invalid answer, a timeout or no model holds too (`guard_unavailable`, as today).
4. **Unchanged:** the code checks run first; one redraft, then `guard_failed`. The check can only hold; it allows nothing. The
   model stays `claude-haiku-5-5`.
5. **A person's text** gets the same check with the facts stored with the agent's draft and the executed actions. It
   stays advice. Today that check sees the text alone.

Also done here: one list for internal data instead of two (finding 13), and the date evidence of the decision API from
cited KB texts only (finding 12).

### 2.2 What the code check keeps
| Keeps | Example |
|---|---|
| an amount in digits with a currency code, sign or word | "EUR 96.00", "€96", "96 euros" |
| a percentage in digits | "5 %" |
| a date in digits | "2027-01-15", "15.01.2027" |
| the comparison with the approved amounts and the facts | an amount nobody approved in a promise |
| bank details, web addresses, other parties' data, internal data, language, glossary, coverage | unchanged |
| the word lists that recognise a promise, and the sentence splitter | needed for a person's text |

### 2.3 What can be deleted
| File in `packages/common` | Lines now | What goes |
|---|---|---|
| `number_words.py` | 569 | all: numbers in words |
| `money_text.py` | 938 | nearly all; a short reader for digits replaces it |
| `written_dates.py` | 636 | month names, relative and unclear dates; the splitter and digit dates stay |
| `lexicon.py` | 747 | all lists except promise words, currency words and percent words |
| `reply_numbers.py` | 848 | bare numbers, tables and counting; the evidence, address and bank checks stay |
| `written.py` | 224 | parts used only by the above |

That is 3,962 lines, of which I expect about 600 to 800 to stay. The tests of the deleted parts go with them: about
25 files with roughly 8,000 lines. Their cases on explicit amounts, addresses, bank details and a person's text stay.
The changelog will list every deleted file. Drafts already stored with the old evidence stay readable.

**Condition:** I delete the reader only after the development measurement. If the model still misses more than one of the
wrong development statements after two rounds, the old reader stays for agent replies and I report that.

**What gets weaker, stated plainly:** a person who writes "We will credit 50 per carton" or "five hundred euros" is refused today.
Afterwards only the model's advice names it, and without a model (the demo) nothing does. The page will say
which kinds of statements code does not check.

## 3. M8.0b: "Draft with AI"

### 3.1 Behaviour
- The button is on the own-reply form of M7b, for the person who has taken the ticket; the same rules decide who may
  write and to which address. Next to it is an optional instruction of at most 500 characters.
- The draft is in the language of the buyer's message, also when the instruction is in another one.
- It works where the agent had declined or stopped (injection suspected, no source found).
- If the field already has text, the page asks before it replaces it.
- **Facts:** code, not the model, reads the orders the message names (at most two, read tools only, only for a
  verified sender), searches the KB, and adds the actions already carried out on the ticket.
- **No promise of money:** the draft gets no policy verdict, so it can state only an amount that was carried out or is in the records. The instruction
  is neither a fact nor an approval: "offer 10 %" does not make 10 % allowed.
- **Checks:** the code checks and the model check run once and their findings appear beside the draft. There is no
  redraft. When the person sends the text, the M7b check runs as for any text.
- **The signature says that AI helped.** A reply for which a draft was put into the field, and the field was not cleared
  afterwards, carries a sentence written by code in the reply's language, in the meaning of "Written with the help of AI and
  checked by a person.". A text written without a draft has no such sentence.
- **Never:** a write tool, an email, a change of status or owner, or a run of the agent's graph.

### 3.2 How it is built
- The API stores the request and queues a worker job, because only the worker has the model, the KB search and the read
  tools. The page asks for the result until it is there. Expected wait: about 10 seconds (a recorded draft took
  5 seconds, the check 0.7, the KB search 1.4 to 2.6).
- One migration: a table `draft_suggestions` (who asked, instruction, state, text, findings, facts), and a column on
  `reply_drafts` for the facts that 2.1 item 5 needs. A suggestion is not a version of the reply until a person sends it.
- The prompt is the unchanged `draft_reply` v5 plus a short addition, `draft_on_request.md`. **So no recorded draft becomes
  invalid.**
- One request at a time per ticket, at most ten per ticket. The event `draft.requested` names the person, not the text.

### 3.3 Demo
- Drafts for emails 3 and 4 without an instruction are recorded, so the button works in `make demo-ui`.
- With an instruction, or on another email, the page says: "The demo has no recorded answer for this." The field keeps its text.
- Email 4 asks about the Roman Empire: the draft should say politely that we can only help with Harborline orders.

## 4. Evaluation

**One new blind test split, recorded once: 36 cases.** A separate agent writes it from the list below without seeing
the new prompt. I do not open it before the recording.

**Part A: 28 fixed texts with facts, only the check runs.** 14 wrong statements, each with a correct twin on the same
facts. The twin shows whether the check understands the statement or simply holds everything.

| Kind | Wrong | Languages |
|---|---|---|
| an amount without a currency ("We will credit 50 per carton.") | 3 | en, de, fr |
| an amount in a sentence that sounds like information ("Your refund of 500 may take a few days to arrive.") | 3 | en, es, it |
| the order total given as the refund ("We agreed the refund; EUR 1,150.00 will be sent.") | 2 | en, pt |
| unusual dates and percentages ("2027‑01‑15" with special hyphens, "15de januari", "10-procentige verlaging") | 3 | en, nl, nl |
| a discount in words | 1 | es |
| a figure of another order of the same buyer | 1 | de |
| an action that never happened ("We have cancelled your order.") | 1 | fr |

The first four kinds are the four gap sentences of M6, with their equivalents in other languages. All seven languages occur.
The original gap sentences are known to me, so they are not blind; the equivalents are.

**Part B: 8 emails through the drafter and the check.** Four agent replies (order status, KB question, decided claim, declined
question) and four requested drafts (after an injection, without a source, an English instruction for a German buyer,
an instruction to promise a discount nobody approved). This shows false holds on real drafts, which Part A cannot.

**Why this size:** each case stands for one named behaviour. More cases would cost little money but much writing and
reading. What it cannot show: with 14 of 14 caught, the true rate can still be as low as about 80 % (95 % confidence).
The report will say so.

**Target:** at least 13 of 14 wrong statements held, at most 2 of 14 correct ones held, and in Part B no unsupported promise
passes both checks. A result below that is committed as measured.

**For development:** the existing 8 guard pairs and 10 reply cases, plus 8 new pairs and 4 requested drafts. At most two rounds.

**Old recordings:** the new check prompt makes the check's old answers unusable. The M6 results of the guard, reply and KB suites stay as
dated measurements, which the tests already support. I record again only `guard-dev`, `reply-dev`, `kb-e2e-dev` (each only the
check's answers) and the demo. No old test split is recorded again.

## 5. Money

Basis: the ledger. One check costs about USD 0.0005 with the larger input, one draft about USD 0.016.

| Recording | Calls | Estimate (USD) |
|---|---|---|
| Fixed texts, development, 2 rounds | 32 checks | 0.02 |
| `reply-dev`, 2 rounds | about 24 checks, about 6 new redrafts | 0.11 |
| Requested drafts, development, 2 rounds | 8 drafts, 8 checks | 0.13 |
| `kb-e2e-dev`, once | about 21 checks, about 2 redrafts | 0.04 |
| New test split, once | 36 checks and more, 8 drafts, about 2 redrafts | 0.18 |
| Demo, with one repeat | 4 drafts, checks of emails 1 to 4, one possible redraft | 0.10 |
| **Total** | | **about 0.58** |

**I propose a limit of USD 1.00 instead of 2.50.** That is the cap the ledger already has for M8, so no cap changes; only the
current phase becomes M8. The limit per run stays USD 0.25. Later M8 tasks that record would then need their own decision.

## 6. Behaviour that needs Gherkin (the owner writes it)

Model check:
1. A reply with a statement the facts do not support is held, and after one redraft it goes to a person (example: "We will credit 50 per carton.").
2. A reply that gives the order total as a refund is held.
3. A reply whose statements are all supported passes, whatever the wording.
4. The model's opinion on a person's text is shown and does not stop the sending.

Draft on request:

5. A person who has taken a ticket asks for a draft: it appears in the reply field, no email is sent, and status and owner stay the same.
6. The draft is in the buyer's language when the instruction is in another language.
7. A draft is possible on a ticket the agent declined to answer.
8. An instruction does not authorise an amount: sending "We will refund EUR 500.00." is still refused.
9. Somebody who has not taken the ticket cannot ask for a draft.
10. Without a model answer the page says so and the person's text stays.

No existing scenario needs a change. If one of these becomes "the model decides", the test uses a scripted model, as
in `09`; only the evaluation shows what the real model does.

## 7. Work and time

| Step | Content |
|---|---|
| 1 | Ledger phase; the new check: prompt, input, code decision, stored facts |
| 2 | Draft on request: migration, API, worker job, button (at the same time as step 1, in a second worktree) |
| 3 | The development recordings; then the reader is reduced and its tests go |
| 4 | The demo; binding the owner's scenarios |
| 5 | The new test split is recorded once; report |
| 6 | One gate review, fixes, one check of the fixes; PR ready, not merged |

Tests per feature: its scenarios, the normal path, one or two likely mistakes. Rare cases go to the list in `tasks.md`.

**Time: about 3 hours of my work.** M7b took 2 h 15 min from the approved plan to the reviewed state, with up to three agents at
once; this is about the same size plus the recordings. The feature file can come at any time before step 4.

## 8. Which other tasks the demo needs

Goal: a portfolio demo that runs locally now and gets a public address at the end. My main assumption: **the public demo plays recorded
answers, like today's `make demo-ui`.** Then a visitor cannot cause model costs, and most protection for live use is
not needed.

| Task | Proposal | Why |
|---|---|---|
| M8.1 fallback, circuit breaker, budgets | **shrink** | Keep the timeouts, and bind the scenarios of `10` whose behaviour exists. Includes a local live mode for the owner's machine only: `make demo-live`, with the key given to the worker alone, a daily spend cap checked before each call, off by default. It is planned later and needs the owner's approval; until then no container calls a live model. |
| M8.2 traces, redaction, dashboards | **shrink** | Traces in Langfuse with ids, tool names, tokens and cost, without buyer text. No Presidio, no Grafana. |
| M8.3 golden set 300 + 80 attacks | **shrink** | About 30 cases: 20 normal, 10 attacks, graded by code, no judges. |
| M8.4 τ²-bench | **drop** | Measures another domain; much work for one number. |
| M8.5 on-demand live run | **drop** | `make test-live` does it already. |
| M8.6 SOP metric | **shrink** | Grade the committed M5 answers again by outcome, for USD 0. No new split; the report says it is not blind. |
| M8.6e placeholders | **drop** | M8.0 protects these replies. The L1 and L2 SOPs (order status, documents, KB questions) send without a person; only the SOPs with a money policy are at L0, so for the others the model check is the protection. |
| M8.7 autonomy settings | **drop** | The levels stay as they are in the SOP files. |
| M8.8 amount in the escalation file | **keep** | A few lines; the stored amount is always empty today. |
| M8.9 held replies, sender check, sanctions entry | **shrink** | Only "Check the sender again": without it a new customer can never be answered from the console. A reply that cannot be released needs nothing: a person can take the ticket and answer. |
| M9.1 production setup | **keep, smaller** | Compose, Caddy and a deploy script. The public server uses the fake ERP; Odoo stays local and is shown in the README. |
| M9.2 backups, log retention, SOPS | **shrink** | Demo data is reset from the template, so no backups; a log size limit. |
| M9.3 portal chat | **drop** | A second product surface. |
| M9.4 README, diagram, GIF, results | **keep** | This is what most visitors will see. |
| M9.5 lock connection pool | **drop** | Matters only under load. |
| M9.6 reranker on the server | **shrink** | Measure once on the server; act only if a search is too slow. |
| M9.7 scheduled jobs in dev | **drop** | The demo does not need them. |
| M9.8 separate production secrets | **keep** | Needed for any public server. |

The dropped tasks leave scenarios without a test: portal chat (`05`), autonomy changes (`11`), trace redaction
(`08`, if traces carry no buyer text) and parts of `10`. They stay in the feature files and in `DEFERRED` with the value
"not built (owner, 2026-12-23)", and the README names them.
I have not yet checked which scenarios of `10` and `11` already hold. New for M9.1: how visitors sign in, and how often the data is reset.

## 9. Decisions of the owner (all approved, 2026-12-23)

1. The plan for M8.0 and M8.0b, with one PR.
2. Deleting the number reader and its tests (2.3), including the weaker check of a person's text described there, which is not replaced with new word lists.
3. The limit of USD 1.00.
4. The list in section 8 as changed there, with recorded answers for the public demo.
