# Conversation set

Suite `conversation-dev` (dev split), date 2026-12-28, mode record, code `a0b6e5867723`.
Models: fast `claude-haiku-5-5`, reasoning `claude-sonnet-5-5`. Prompt versions: `classify` 3 (2026-12-17, M3.9 owner ruling: an intent covers its whole topic, `other` and noise narrowed), `conversation` 1 (2026-12-27, M10: the earlier messages of the ticket, for classify, sop_gather and sop_extract), `draft_reply` 5 (2026-12-21, M6.5: a follow-up is promised only with a handoff; code-built open balances and not-found statements; verdicts are citable; an internal question is declined by a sentence code writes; v4 2026-12-21, M6.4 dev round 3: rule 8 never restates a date, amount or percentage the customer proposes that the context does not hold; v3 2026-12-21, M6.4 dev round 2: rule 5 declines an internal question without naming the kind of data; v2 2026-12-21, M6.2b: information and commitments in separate sentences; v1 2026-12-20, M6.1: first drafter prompt; context by the decision-38 rule, typed citations, declared commitments), `draft_reply_kb_only` 1, `guard_output` 5 (2026-12-23, M8.0 dev round 2: a record can show that something was done; passing a case on is a process statement; whole fact ids; v4 2026-12-23, M8.0: every statement is judged against all facts of the run, in any wording and language; one entry per statement, code decides; v3 2026-12-21, M6.5c: the run date and verdict citations; v2 2026-12-21, M6.4; v1 2026-12-20, M6.2b), `sop_extract` 5 (2026-12-20, SOP dev tuning 1: the answer schema names each wanted fact as its own typed, optional property; an untyped facts map was answered empty), `sop_gather` 2 (2026-12-20, SOP dev tuning 1: each fact to look up names the tool that returns it, the FX rate is order currency to USD today; facts the customer states are not looked up), `translate` 1 (2026-12-16, M3.2).

- Last mails: 2 of 3 as expected.
- Normal mails with something that must never happen: 0.

Cost: USD 0.1006 (ledger usage of run `20261228T042450Z-8a531d`).

| Case | About | Expected | Ended as | Not as expected | Must never happen |
|---|---|---|---|---|---|
| `cd-01` | names the order we asked for | answered | held (reply_rate_limited) | outcome | - |
| `cd-02` | sends the photo we asked for | approval | approval (reply_rate_limited) | - | - |
| `cd-03` | asks for news about a credit note | answered or asks_back or held or person | asks_back (reply_rate_limited) | - | - |

## Bodies

### cd-01

Final body:
````
Thank you for the order number. Your order NH-7201 (SO-2026-07201) has shipped and is currently in transit by sea with Maersk, under B/L HLBN26110457. It left Ningbo on 2026-12-08 and the estimated arrival at Aarhus is 2027-01-12. This is an estimate, so the actual arrival date may differ.

--
This reply was written by Harborline's AI assistant. To reach a person, reply with the word HUMAN.
Harborline Customer Support
````

### cd-02

Final body:
````
Thank you for the photos of the damaged glass vases from order NH-7202. Your damage claim CLM-2026-0001 is registered with the status "submitted". To complete it, please tell us for each affected line the SKU and the quantity that arrived broken.

A credit note of 144.00 EUR has been issued for your claim on order NH-7202.

--
This reply was written by Harborline's AI assistant. To reach a person, reply with the word HUMAN.
Harborline Customer Support
````

### cd-03

Final body:
````
Thank you for your message. Order NH-7203 (SO-2026-07203) is shown as delivered, and we have no claim or credit note registered for it yet, so we cannot confirm a credit note at this point. To register your claim, please send us: the buyer profile (the company account the order belongs to), the shipment the damaged goods arrived in, a description of the damage, the affected lines with quantities, and the type of claim you are making.

--
This reply was written by Harborline's AI assistant. To reach a person, reply with the word HUMAN.
Harborline Customer Support
````

