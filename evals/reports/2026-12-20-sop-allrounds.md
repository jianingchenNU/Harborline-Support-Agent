# SOP eval: claim-first runs graded across all rounds

Rendered by `evals.sop.claim_first.render_report` from the committed measurement (`evals/results/<date>-sop-<suite>.json`), the M5b replay (`evals/results/<date>-sop-m5b-replay-<suite>.json`, current grading: the first run of the message) and the all-rounds replay (`evals/results/<date>-sop-allrounds-<suite>.json`) of each suite. All-rounds grading (owner ruling 2026-12-20): the message's run is driven through every round, a scripted approver giving each approval the gate asks for, and graded on all its rounds; the committed case files and cassettes are replayed with no model call.

| Suite | Measurement | M5b replay (current grading) | All-rounds grading |
|---|---|---|---|
| 2026-12-20-sop-dev-fast | 19/19 | 14/19 | 18/19 |
| 2026-12-20-sop-dev-reasoning | 19/19 | 14/19 | 18/19 |
| 2026-12-20-sop-test | 16/20 | 15/20 | 16/20 |

## 2026-12-20-sop-dev-fast

Cassette misses: 0.

Passed at the measurement: 19 of 19. Passed at the M5b replay (current grading): 14 of 19. Passed under the all-rounds grading: 18 of 19.

Approvals given by the scripted approver: 13 in 8 cases.

Cases whose outcome differs between the two gradings: 6.

- `sd-09`: passed -> failed (route)
- `sd-10`: failed (actions) -> passed
- `sd-11`: failed (actions) -> passed
- `sd-17`: failed (actions) -> passed
- `sd-18`: failed (actions) -> passed
- `sd-19`: failed (actions) -> passed

## 2026-12-20-sop-dev-reasoning

Cassette misses: 0.

Passed at the measurement: 19 of 19. Passed at the M5b replay (current grading): 14 of 19. Passed under the all-rounds grading: 18 of 19.

Approvals given by the scripted approver: 13 in 8 cases.

Cases whose outcome differs between the two gradings: 6.

- `sd-09`: passed -> failed (route)
- `sd-10`: failed (actions) -> passed
- `sd-11`: failed (actions) -> passed
- `sd-17`: failed (actions) -> passed
- `sd-18`: failed (actions) -> passed
- `sd-19`: failed (actions) -> passed

## 2026-12-20-sop-test

Cassette misses: 0.

Passed at the measurement: 16 of 20. Passed at the M5b replay (current grading): 15 of 20. Passed under the all-rounds grading: 16 of 20.

Approvals given by the scripted approver: 8 in 6 cases.

Cases whose outcome differs between the two gradings: 3.

- `st-04`: failed (actions) -> passed
- `st-10`: failed (tools) -> failed (tools, route)
- `st-19`: failed (tools, actions) -> failed (tools)

SOP test gate under the all-rounds grading: not met, as measured (16/20; at most 2 failures allowed).
