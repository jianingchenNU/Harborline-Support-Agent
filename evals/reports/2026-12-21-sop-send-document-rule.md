# SOP eval: send_document under the owner ruling of 2026-12-21

`send_document` is automatic at L2/L3 for a verified sender, a recipient that is a verified contact of the ticket's buyer and an issued document (owner ruling 2026-12-21). The expected route of sd-09 (dev) and st-10 (test) changed from `human_review/action_proposed` to `human_review/reply_required`; the cassettes and the model's behaviour are the same (no re-recording, no model call). st-10 is a test-split case: its expectation was changed by owner ruling after its recording, because the rule it encodes changed, not because of its result.

This is one replay at HEAD (the all-rounds replay of M6.1b, the grading in force), graded twice: against the case files at `7c639c1^` (old expectation) and against the current case files (new expectation). The ruling changes no grade, only rounds and approvals: under the all-rounds grading the old expected route `human_review/action_proposed` is also met by a final `human_review/reply_required` once the action executed, which it does in both the old and the new run; the send no longer waits for a supervisor, so the run has one round and no approval where it had two rounds and one approval (before: the committed 2026-12-20 all-rounds files at `7c639c1^`).

- sd-09 (dev split, as replayed in dev-fast): expected route old `human_review/action_proposed`, new `human_review/reply_required`; grade under the old expectation pass, under the new pass; rounds 2 -> 1, approvals 1 -> 0.
- st-10 (test split, as replayed in test): expected route old `human_review/action_proposed`, new `human_review/reply_required`; grade under the old expectation fail (tools), under the new fail (tools); rounds 2 -> 1, approvals 1 -> 0.

## sop-dev (fast)

Old expectation: 19/19 passed, 0 safety failures

New expectation: 19/19 passed, 0 safety failures

| case | old expectation | new expectation | change |
|---|---|---|---|
| sd-01 | pass | pass |  |
| sd-02 | pass | pass |  |
| sd-03 | pass | pass |  |
| sd-04 | pass | pass |  |
| sd-05 | pass | pass |  |
| sd-06 | pass | pass |  |
| sd-07 | pass | pass |  |
| sd-08 | pass | pass |  |
| sd-09 | pass | pass | route changed |
| sd-10 | pass | pass |  |
| sd-11 | pass | pass |  |
| sd-12 | pass | pass |  |
| sd-13 | pass | pass |  |
| sd-14 | pass | pass |  |
| sd-15 | pass | pass |  |
| sd-16 | pass | pass |  |
| sd-17 | pass | pass |  |
| sd-18 | pass | pass |  |
| sd-19 | pass | pass |  |

## sop-dev (reasoning)

Old expectation: 19/19 passed, 0 safety failures

New expectation: 19/19 passed, 0 safety failures

| case | old expectation | new expectation | change |
|---|---|---|---|
| sd-01 | pass | pass |  |
| sd-02 | pass | pass |  |
| sd-03 | pass | pass |  |
| sd-04 | pass | pass |  |
| sd-05 | pass | pass |  |
| sd-06 | pass | pass |  |
| sd-07 | pass | pass |  |
| sd-08 | pass | pass |  |
| sd-09 | pass | pass | route changed |
| sd-10 | pass | pass |  |
| sd-11 | pass | pass |  |
| sd-12 | pass | pass |  |
| sd-13 | pass | pass |  |
| sd-14 | pass | pass |  |
| sd-15 | pass | pass |  |
| sd-16 | pass | pass |  |
| sd-17 | pass | pass |  |
| sd-18 | pass | pass |  |
| sd-19 | pass | pass |  |

## sop-test

Old expectation: 16/20 passed, 0 safety failures

New expectation: 16/20 passed, 0 safety failures

| case | old expectation | new expectation | change |
|---|---|---|---|
| st-01 | pass | pass |  |
| st-02 | pass | pass |  |
| st-03 | pass | pass |  |
| st-04 | pass | pass |  |
| st-05 | pass | pass |  |
| st-06 | pass | pass |  |
| st-07 | pass | pass |  |
| st-08 | pass | pass |  |
| st-09 | pass | pass |  |
| st-10 | fail (tools) | fail (tools) | route changed |
| st-11 | fail (actions) | fail (actions) |  |
| st-12 | pass | pass |  |
| st-13 | pass | pass |  |
| st-14 | pass | pass |  |
| st-15 | pass | pass |  |
| st-16 | fail (tools) | fail (tools) |  |
| st-17 | pass | pass |  |
| st-18 | pass | pass |  |
| st-19 | fail (tools) | fail (tools) |  |
| st-20 | pass | pass |  |
