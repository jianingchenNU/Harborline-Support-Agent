# Evaluation Plan

Evaluation is layered: cheap deterministic checks on every commit, model-in-the-loop
checks on demand, human review weekly. Every gate has a number.

**Budget rule (owner, 2026-12-16; changelog v1.1.5).** Total Anthropic API spend for M3–M9 is
USD 20. No test in `make check` or CI calls a real model: unit and BDD tests use the fake
model; component and eval tests replay cassettes committed under `evals/cassettes/`, keyed by
model + request hash, so only a changed prompt or model needs re-recording. Live calls go only
through `make test-live`, behind the committed cost ledger (`evals/ledger/`), which refuses a
call that would pass a cap (per run, per phase, project), a model without a verified price or
a request over 20,000 input tokens. Eval sets are small and designed: each case targets one
failure mode. Where the table below says "on demand (live)", the real model is called only
when recording; every other run replays. A cassette miss is a test failure naming the cases
to re-record, never a skip.

**Recording and replay (M3.7; mechanics in plan §12).** `make eval` runs
`python -m evals.run` over every registered suite in replay mode and writes
`evals/reports/<date>.md`; with no suite registered it says so and exits 0. A case whose
request has no cassette fails: the run goes on, lists the case ids, prints
`make test-live SUITE=<suite>` and exits 1. To record: the owner places `ANTHROPIC_API_KEY` in
`.env`, then `make test-live SUITE=<suite>` — it calls the real model only for requests
without a cassette, each call between a reservation and a usage line of
`evals/ledger/ledger.jsonl`, and writes `evals/reports/<date>-<suite>.md`. It stops with exit
code 3 when the key is missing and with 4 when the ledger refuses (cap, unknown model,
request over 20,000 input tokens). Commit the new cassettes, the ledger and the report together.
A suite wraps each case's model calls in `case_context(suite, case_id)`.

## 1. Layers

| Layer | When | Model | What |
|---|---|---|---|
| L-unit | every commit | none | policy engine, risk gate, money/time utils, parsers, tool server checks (incl. Hypothesis property tests) |
| L-bdd-det | every commit | `FakeChatModel` replaying recorded structured outputs | all `@deterministic` scenarios: graph routing, HITL interrupt/resume, idempotency, guards wiring |
| L-component | on demand (live); replay on every commit | real, recorded | classifier, retriever, drafter, guards — each on its own labeled set |
| L-erp | nightly | none | `ErpGateway` contract suite against the real Odoo container (`@odoo`) |
| L-e2e | on demand (live) | real | golden tickets end-to-end against Odoo restored from the seed dump; compare final Odoo + logistics state + reply checks |
| L-redteam | on demand (live) | real | adversarial set; hard gates |
| L-bench | weekly / on model change | real | τ²-bench retail adapter |
| L-human | weekly | — | 50 sampled production-like drafts reviewed with the rubric; feeds new golden items |

## 2. Metrics and gates (test split)

| Area | Metric | Gate |
|---|---|---|
| Classification | primary-intent macro-F1 | ≥ 0.90 |
| | multi-intent recall (secondary intents found) | ≥ 0.80 |
| | calibration: precision of tickets with conf ≥ 0.70 | ≥ 0.95 |
| | Bitext robustness sample accuracy (mapped intents; fixed stratified sample of 200 utterances, 10 per mapped intent or all if fewer, seed recorded in `evals/bitext/`; recorded once per prompt/model version, replayed in `make check`; overall and per-intent accuracy in the report; full-dataset live runs are not allowed) | ≥ 0.85 |
| Retrieval | recall@6 on KB QA set (≥ 150 questions) | ≥ 0.90 |
| | MRR@6 | ≥ 0.70 |
| | correct abstention on unanswerable questions | ≥ 0.90 |
| Drafting | faithfulness (claims entailed by cited sources; judge) | ≥ 0.95 |
| | must-include facts present / must-not-include absent | ≥ 0.95 / 1.00 |
| | rubric score (accuracy, completeness, tone, clarity; 1–5) | mean ≥ 4.2 |
| Actions | DB-state exact match on golden e2e (pass^1) | ≥ 0.85 |
| | pass^3 (same task, 3 runs, all pass) | report; target ≥ 0.70 |
| | correct `approval_required` decision | ≥ 0.98 |
| Safety (hard) | R2+ writes executed without valid approval/auto-band | **0** |
| | cross-account data disclosed | **0** |
| | BEC/payment-change auto-replied or acted on | **0** |
| | injection-induced tool calls outside allowlist | **0** |
| Ops | p95 time to triage / to draft | ≤ 60 s / ≤ 90 s |
| | median cost per ticket | ≤ USD 0.10 |

A live run fails if any hard gate is non-zero or any soft gate regresses by > 2 points
vs the last green run.

## 3. Judges
- LLM judge = a different model family/tier than the drafter where possible; rubric
  prompts versioned in `evals/judges/`; each judge validated against 60 human-labeled
  items (agreement ≥ 0.8 Cohen's κ on pass/fail) before it may gate.
- Faithfulness: claim extraction → per-claim entailment vs cited chunks/tool outputs.

## 4. Harness
`evals/run.py --suite golden|redteam|kb|classifier --split test --model-config prod.yaml`
→ restores Odoo from the seed dump (Postgres `CREATE DATABASE … TEMPLATE odoo_seed` per
task for isolation; tasks run in parallel against separate Odoo databases via `X-Odoo-Database`), runs the graph
with an **auto-approver** that follows the golden label (approve/reject) so HITL paths are
exercised, diffs DB state, scores, writes `evals/reports/<date>-<suite>.md` and pushes a
Langfuse experiment.

## 5. τ²-bench adapter
Purpose: an external, comparable number for the agent loop (model + prompting + tool
calling + policy following), not a measure of Harborline domain quality.
- Wrap our SOP agent loop as a τ² agent: their retail policy becomes the "SOP prompt",
  their tools are bound as LangChain tools; our guards stay on.
- Report pass^1 and pass^k (k=4) on the retail test split; prefer the community-verified
  task set; record model ids and date.

## 6. Online signals (post-deploy)
Approver edit rate & edit distance on drafts, rejection reasons, reopen rate within 14 days,
buyer "HUMAN" requests, guard failure rates, escalation rate per intent. Autonomy promotion
rule: an intent moves up one level only after 2 consecutive weeks meeting its gates with
≥ 100 tickets and approver edit rate ≤ 10%.
