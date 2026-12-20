# SOP eval: replay on the M5b graph

Rendered by `evals.sop.m5b_replay.render_replay_report` from the committed measurement (`evals/results/<date>-sop-<suite>.json`) and the M5b replay (`evals/results/<date>-sop-m5b-replay-<suite>.json`) of each suite: the committed cassettes replayed on the M5b graph with no model call (m5b-plan §4.9). A case is listed when its passed flag, failing dimensions or safety codes differ.

## 2026-12-20-sop-dev-fast

Cassette misses: 0.

Passed at the measurement: 19 of 19. Passed at the M5b replay: 14 of 19.

Cases whose outcome differs: 5.

- `sd-10`: passed -> failed (actions)
- `sd-11`: passed -> failed (actions)
- `sd-17`: passed -> failed (actions)
- `sd-18`: passed -> failed (actions)
- `sd-19`: passed -> failed (actions)

## 2026-12-20-sop-dev-reasoning

Cassette misses: 0.

Passed at the measurement: 19 of 19. Passed at the M5b replay: 14 of 19.

Cases whose outcome differs: 5.

- `sd-10`: passed -> failed (actions)
- `sd-11`: passed -> failed (actions)
- `sd-17`: passed -> failed (actions)
- `sd-18`: passed -> failed (actions)
- `sd-19`: passed -> failed (actions)

## 2026-12-20-sop-test

Cassette misses: 0.

Passed at the measurement: 16 of 20. Passed at the M5b replay: 15 of 20.

Cases whose outcome differs: 4.

- `st-04`: passed -> failed (actions)
- `st-11`: passed -> failed (actions)
- `st-12`: failed (facts) -> passed
- `st-19`: failed (tools) -> failed (tools, actions)

SOP test gate at the M5b replay: not met, as measured (15/20; at most 2 failures allowed).
