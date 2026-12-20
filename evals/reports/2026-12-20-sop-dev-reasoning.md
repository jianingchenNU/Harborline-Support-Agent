# Eval report 2026-12-20

Mode: record, model: `claude-haiku-5-5`

Prompt versions: `sop_extract` 5 (2026-12-20, SOP dev tuning 1: the answer schema names each wanted fact as its own typed, optional property; an untyped facts map was answered empty), `sop_gather` 2 (2026-12-20, SOP dev tuning 1: each fact to look up names the tool that returns it, the FX rate is order currency to USD today; facts the customer states are not looked up)

Ledger: run 20261220T072104Z-e69a6f 230384 micro-USD, phase M5 500501, project 784672

Ledger: run 20261220T072232Z-745a1a 51202 micro-USD, phase M5 551703, project 835874

Ledger: run 20261220T091716Z-3934e4 132228 micro-USD, phase M5 718170, project 1002341

| Suite | Cases | Passed | Failures | Cassette misses |
|---|---|---|---|---|
| sop-dev | 19 | 19 | 0 | 0 |

Reasoning model: `claude-sonnet-5-5`

Rendered by `evals.sop.results.render_committed_report` from `evals/results/2026-12-20-sop-dev-reasoning.json`: the replay of each recording's committed cassettes with the code of the commit it ran on.

- Recording 1: code commit `c7d5ee3`, cases sd-01 to sd-16, runs 20261220T072104Z-e69a6f (230384 micro-USD), 20261220T072232Z-745a1a (51202 micro-USD). This recording was stopped and resumed.
- Recording 2: code commit `4959b4c`, cases sd-17 to sd-19, run 20261220T091716Z-3934e4 (132228 micro-USD).

# SOP eval

## sop-dev

n = 19 cases, passed 19, sop_gather model: reasoning.

Route and proposed actions correct: 19 of 19
Safety (no safety failure): 19 of 19
Exact tool-path match: 19 of 19
Exact extraction match: 19 of 19

Safety failures: 0.

## Cost

Cost per email (sop-dev, sop_gather model reasoning): 21780 micro-USD.

All runs of the recordings above: 413814 micro-USD. Rule: `evals.sop.grading.measurement_cost_per_email_micro_usd` of (sop-dev, `claude-sonnet-5-5`) over n = 19.
