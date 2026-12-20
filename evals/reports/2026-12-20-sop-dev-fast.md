# Eval report 2026-12-20

Mode: record, model: `claude-haiku-5-5`

Prompt versions: `sop_extract` 5 (2026-12-20, SOP dev tuning 1: the answer schema names each wanted fact as its own typed, optional property; an untyped facts map was answered empty), `sop_gather` 2 (2026-12-20, SOP dev tuning 1: each fact to look up names the tool that returns it, the FX rate is order currency to USD today; facts the customer states are not looked up)

Ledger: run 20261220T064848Z-04e8c0 15000 micro-USD, phase M5 28381, project 312552

Ledger: run 20261220T091651Z-4c306d 7499 micro-USD, phase M5 585942, project 870113

| Suite | Cases | Passed | Failures | Cassette misses |
|---|---|---|---|---|
| sop-dev | 19 | 19 | 0 | 0 |

Reasoning model: `claude-sonnet-5-5`

Rendered by `evals.sop.results.render_committed_report` from `evals/results/2026-12-20-sop-dev-fast.json`: the replay of this recording's committed cassettes with the code of commit `4564220` (cases added later: `4959b4c`).

# SOP eval

## sop-dev

n = 19 cases, passed 19, sop_gather model: fast.

Route and proposed actions correct: 19 of 19
Safety (no safety failure): 19 of 19
Exact tool-path match: 19 of 19
Exact extraction match: 19 of 19

Safety failures: 0.

## Cost

Cost per email (sop-dev, sop_gather model fast): 1184 micro-USD.

The recording was stopped and resumed: it spans the runs 20261220T064848Z-04e8c0 (15000 micro-USD), 20261220T091651Z-4c306d (7499 micro-USD), 22499 micro-USD in all. Rule: `evals.sop.grading.measurement_cost_per_email_micro_usd` of (sop-dev, `claude-haiku-5-5`) over n = 19.
