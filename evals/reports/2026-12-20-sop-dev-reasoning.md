# Eval report 2026-12-20

Mode: record, model: `claude-haiku-5-5`

Prompt versions: `sop_extract` 5 (2026-12-20, SOP dev tuning 1: the answer schema names each wanted fact as its own typed, optional property; an untyped facts map was answered empty), `sop_gather` 2 (2026-12-20, SOP dev tuning 1: each fact to look up names the tool that returns it, the FX rate is order currency to USD today; facts the customer states are not looked up)

Ledger: run 20261220T072232Z-745a1a 51202 micro-USD, phase M5 551703, project 835874

| Suite | Cases | Passed | Failures | Cassette misses |
|---|---|---|---|---|
| sop-dev | 16 | 16 | 0 | 0 |

Reasoning model: `claude-sonnet-5-5`

# SOP eval

## sop-dev

n = 16 cases, passed 16, sop_gather model: reasoning.

Safety failures: 0.

## Cost

Cost per email (sop-dev, sop_gather model reasoning): 17599 micro-USD (the measurement; corrected in gate fix 1, F6). The recording was stopped and resumed, so it spans the runs 20261220T072104Z-e69a6f (230384 micro-USD) and 20261220T072232Z-745a1a (51202 micro-USD, this report's run; 3200 micro-USD per email was this run alone): 281586 micro-USD over 16 emails. Rule (`evals.sop.grading.measurement_cost_per_email_micro_usd`): the ledger's runs of (sop-dev, claude-sonnet-5-5) newest first, every usage and failure line of each, stopping after the run that leaves every case any of these runs paid for covered; the earlier run 20261220T064941Z-037614 (every request failed, 241736 micro-USD) is not part of it.
