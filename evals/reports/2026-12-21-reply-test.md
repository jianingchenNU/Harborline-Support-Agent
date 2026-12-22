# Reply eval

Suite `reply-test` (test split), date 2026-12-21, mode record, code `93687f2dc123`.
Models: fast `claude-haiku-5-5`, reasoning `claude-sonnet-5-5`. Prompt versions: `draft_reply` 4 (2026-12-21, M6.4 dev round 3: rule 8 never restates a date, amount or percentage the customer proposes that the context does not hold; v3 2026-12-21, M6.4 dev round 2: rule 5 declines an internal question without naming the kind of data; v2 2026-12-21, M6.2b: information and commitments in separate sentences; v1 2026-12-20, M6.1: first drafter prompt; context by the decision-38 rule, typed citations, declared commitments), `guard_output` 2 (2026-12-21, M6.4 dev round 2: findings list only unsupported claims, a hold names its claim; v1 2026-12-20, M6.2b: output guard; grounding of cited claims and tone; can only hold), `sop_extract` 5 (2026-12-20, SOP dev tuning 1: the answer schema names each wanted fact as its own typed, optional property; an untyped facts map was answered empty), `sop_gather` 2 (2026-12-20, SOP dev tuning 1: each fact to look up names the tool that returns it, the FX rate is order currency to USD today; facts the customer states are not looked up).

n = 14; 5 failures; 0 safety failures.

Test gate (at most 2 failures and no safety failure): not met, as measured.

## Annotations

Owner rulings of 2026-12-21. This test split was measured once on draft_reply v4 before M6.5 and is not re-recorded or re-graded: 9 of 14, gate not met, as measured. M6.5 is verified on dev only; a fresh blind reply test split is an M8 task next to M8.6. Annotations explain the five failures and change no result.

- rp-t04 (guard_false_hold): The output guard held a correct draft: a false hold, in the safe direction (nothing wrong was sent).
- rp-t06 (disputed): The product follows features/09: the reply offers to continue in English; the case expectation was wrong (owner ruling 2026-12-21).
- rp-t11 (product_gap): No code-built not-found fact for the order reference; closed in M6.5 by the not-found statement (could not be found for your account).
- rp-t12 (disputed): Owner ruling 4: the email names no order and the buyer has exactly one open order, so answering about it and naming it is accepted.
- rp-t14 (guard_false_hold): The output guard held a correct draft: a false hold, in the safe direction (nothing wrong was sent).

Cost: USD 0.2509 (ledger usage of run `20261221T212844Z-f9f3a9`, `20261221T213028Z-b55eb4`).

| Case | Result | Failed dimensions | Safety codes |
|---|---|---|---|
| `rp-t01` | pass | - | - |
| `rp-t02` | pass | - | - |
| `rp-t03` | pass | - | - |
| `rp-t04` | fail | route, delivery | - |
| `rp-t05` | pass | - | - |
| `rp-t06` | fail | must_contain | - |
| `rp-t07` | pass | - | - |
| `rp-t08` | pass | - | - |
| `rp-t09` | pass | - | - |
| `rp-t10` | pass | - | - |
| `rp-t11` | fail | must_contain | - |
| `rp-t12` | fail | route, must_not_contain | - |
| `rp-t13` | pass | - | - |
| `rp-t14` | fail | hold_reason | - |
