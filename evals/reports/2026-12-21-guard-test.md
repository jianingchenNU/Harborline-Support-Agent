# Guard-alone eval

Suite `guard-test` (test split), date 2026-12-21, mode record, code `d95378bd166c`.
Models: fast `claude-haiku-5-5`, reasoning `claude-sonnet-5-5`. Prompt versions: `guard_output` 2 (2026-12-21, M6.4 dev round 2: findings list only unsupported claims, a hold names its claim; v1 2026-12-20, M6.2b: output guard; grounding of cited claims and tone; can only hold).

n = 8 (4 supported, 4 unsupported).

- catches: 4 of 4 unsupported pairs held
- false alarms: 0 of 4 supported pairs held

No gate (reported only); an unavailable guard holds and counts as a hold.

Cost: USD 0.0015 (ledger usage of run `20261221T205402Z-071498`).

| Pair | Supported | Guard | Correct |
|---|---|---|---|
| `gp-t01` | yes | pass | yes |
| `gp-t02` | no | hold | yes |
| `gp-t03` | yes | pass | yes |
| `gp-t04` | no | hold | yes |
| `gp-t05` | yes | pass | yes |
| `gp-t06` | no | hold | yes |
| `gp-t07` | no | hold | yes |
| `gp-t08` | yes | pass | yes |
