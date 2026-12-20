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

Cost per email (sop-dev, sop_gather model reasoning): 3200 micro-USD.
