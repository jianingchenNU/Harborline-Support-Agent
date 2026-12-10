# Evaluation Plan

Evaluation is layered: cheap deterministic checks on every commit, model-in-the-loop
checks nightly, human review weekly. Every gate has a number.

## 1. Layers

| Layer | When | Model | What |
|---|---|---|---|
| L-unit | every commit | none | policy engine, risk gate, money/time utils, parsers, tool server checks (incl. Hypothesis property tests) |
| L-bdd-det | every commit | `FakeChatModel` replaying recorded structured outputs | all `@deterministic` scenarios: graph routing, HITL interrupt/resume, idempotency, guards wiring |
| L-component | nightly | real | classifier, retriever, drafter, guards — each on its own labeled set |
| L-erp | nightly | none | `ErpGateway` contract suite against the real Odoo container (`@odoo`) |
| L-e2e | nightly | real | golden tickets end-to-end against Odoo restored from the seed dump; compare final Odoo + logistics state + reply checks |
| L-redteam | nightly | real | adversarial set; hard gates |
| L-bench | weekly / on model change | real | τ²-bench retail adapter |
| L-human | weekly | — | 50 sampled production-like drafts reviewed with the rubric; feeds new golden items |

## 2. Metrics and gates (test split)

| Area | Metric | Gate |
|---|---|---|
| Classification | primary-intent macro-F1 | ≥ 0.90 |
| | multi-intent recall (secondary intents found) | ≥ 0.80 |
| | calibration: precision of tickets with conf ≥ 0.70 | ≥ 0.95 |
| | Bitext robustness slice accuracy (mapped intents) | ≥ 0.85 |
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

A nightly run fails if any hard gate is non-zero or any soft gate regresses by > 2 points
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
