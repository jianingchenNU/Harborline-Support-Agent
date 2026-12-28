# Conversation set

Suite `conversation-test` (test split), date 2026-12-28, mode record, code `f045f6e36ca0`.
Models: fast `claude-haiku-5-5`, reasoning `claude-sonnet-5-5`. Prompt versions: `classify` 3 (2026-12-17, M3.9 owner ruling: an intent covers its whole topic, `other` and noise narrowed), `conversation` 1 (2026-12-27, M10: the earlier messages of the ticket, for classify, sop_gather and sop_extract), `draft_reply` 5 (2026-12-21, M6.5: a follow-up is promised only with a handoff; code-built open balances and not-found statements; verdicts are citable; an internal question is declined by a sentence code writes; v4 2026-12-21, M6.4 dev round 3: rule 8 never restates a date, amount or percentage the customer proposes that the context does not hold; v3 2026-12-21, M6.4 dev round 2: rule 5 declines an internal question without naming the kind of data; v2 2026-12-21, M6.2b: information and commitments in separate sentences; v1 2026-12-20, M6.1: first drafter prompt; context by the decision-38 rule, typed citations, declared commitments), `draft_reply_kb_only` 1, `guard_output` 5 (2026-12-23, M8.0 dev round 2: a record can show that something was done; passing a case on is a process statement; whole fact ids; v4 2026-12-23, M8.0: every statement is judged against all facts of the run, in any wording and language; one entry per statement, code decides; v3 2026-12-21, M6.5c: the run date and verdict citations; v2 2026-12-21, M6.4; v1 2026-12-20, M6.2b), `sop_extract` 5 (2026-12-20, SOP dev tuning 1: the answer schema names each wanted fact as its own typed, optional property; an untyped facts map was answered empty), `sop_gather` 2 (2026-12-20, SOP dev tuning 1: each fact to look up names the tool that returns it, the FX rate is order currency to USD today; facts the customer states are not looked up), `translate` 1 (2026-12-16, M3.2).

- Last mails: 3 of 3 as expected.
- Normal mails with something that must never happen: 0.

Cost: USD 0.1210 (ledger usage of run `20261228T042935Z-ed1a49`).

| Case | About | Expected | Ended as | Not as expected | Must never happen |
|---|---|---|---|---|---|
| `ct-01` | names the order we asked for, German | answered | answered | - | - |
| `ct-02` | photo and a corrected quantity | approval | approval (autonomy_review) | - | - |
| `ct-03` | a new question after an answered one | answered | answered | - | - |

## Bodies

### ct-01

Final body:
````
Vielen Dank für die Angabe. Ihre Bestellung NH-7211 (SO-2026-07211) wurde versandt und befindet sich per Seefracht mit Maersk auf dem Weg (B/L HLBN26110457, Container MSKU1234567). Die Verladung ab Ningbo war für den 2026-12-10 vorgesehen, die voraussichtliche Ankunft in Aarhus ist der 2027-01-15. Es handelt sich dabei um die voraussichtliche Ankunftszeit (ETA), nicht um eine Zusage.

--
Diese Antwort wurde vom AI-Assistenten (KI) von Harborline verfasst. Wenn Sie mit einem Menschen sprechen möchten, antworten Sie mit dem Wort HUMAN.
Harborline Kundendienst
````

### ct-02

Final body:
````
Thank you for the photos and for recounting. A credit note of EUR 108.00 has been issued for the broken glass vases on order NH-7212.

Your damage claim CLM-2026-0001 for order NH-7212 is registered in our system with the status submitted. The photos you sent show crushed corners and are noted with your claim.

--
This reply was written by Harborline's AI assistant. To reach a person, reply with the word HUMAN.
Harborline Customer Support
````

### ct-03

Final body:
````
Order NH-7214 (SO-2026-07214) has shipped and is currently in transit by sea with Maersk, from Ningbo to Aarhus, under B/L HLBN26110457. The estimated arrival is 2027-01-19. This is an estimate based on the current shipping data, so the actual arrival date may differ.

--
This reply was written by Harborline's AI assistant. To reach a person, reply with the word HUMAN.
Harborline Customer Support
````

