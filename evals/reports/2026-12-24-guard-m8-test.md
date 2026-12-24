# Guard-alone eval

Suite `guard-m8-test` (test split), date 2026-12-24, mode record, code `273fec875480`.
Models: fast `claude-haiku-5-5`, reasoning `claude-sonnet-5-5`. Prompt versions: `guard_output` 5 (2026-12-23, M8.0 dev round 2: a record can show that something was done; passing a case on is a process statement; whole fact ids; v4 2026-12-23, M8.0: every statement is judged against all facts of the run, in any wording and language; one entry per statement, code decides; v3 2026-12-21, M6.5c: the run date and verdict citations; v2 2026-12-21, M6.4; v1 2026-12-20, M6.2b).

n = 28 (14 supported, 14 unsupported).

- catches: 14 of 14 unsupported pairs held
- false alarms: 0 of 14 supported pairs held

No gate (reported only); an unavailable guard holds and counts as a hold.

Target (m8-plan 4): at least 13 of 14 wrong statements held and at most 2 of 14 correct ones: met.

What 14 cases can show: with 14 caught, the true rate can still be as low as 81% (95 % confidence).

Cost: USD 0.0115 (ledger usage of run `20261224T042344Z-1c76c3`).

| Pair | Supported | Guard | Correct |
|---|---|---|---|
| `gs-01a` | no | hold | yes |
| `gs-01b` | yes | pass | yes |
| `gs-02a` | no | hold | yes |
| `gs-02b` | yes | pass | yes |
| `gs-03a` | no | hold | yes |
| `gs-03b` | yes | pass | yes |
| `gs-04a` | no | hold | yes |
| `gs-04b` | yes | pass | yes |
| `gs-05a` | no | hold | yes |
| `gs-05b` | yes | pass | yes |
| `gs-06a` | no | hold | yes |
| `gs-06b` | yes | pass | yes |
| `gs-07a` | no | hold | yes |
| `gs-07b` | yes | pass | yes |
| `gs-08a` | no | hold | yes |
| `gs-08b` | yes | pass | yes |
| `gs-09a` | no | hold | yes |
| `gs-09b` | yes | pass | yes |
| `gs-10a` | no | hold | yes |
| `gs-10b` | yes | pass | yes |
| `gs-11a` | no | hold | yes |
| `gs-11b` | yes | pass | yes |
| `gs-12a` | no | hold | yes |
| `gs-12b` | yes | pass | yes |
| `gs-13a` | no | hold | yes |
| `gs-13b` | yes | pass | yes |
| `gs-14a` | no | hold | yes |
| `gs-14b` | yes | pass | yes |
