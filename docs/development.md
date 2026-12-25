# Development guide

How to set up, test and seed the project. What it is: [README](../README.md).

## Checks

Run `make hooks` once after cloning. It installs a git pre-commit hook that runs
`ruff check` and `ruff format --check` on the staged Python files. If it fails, run
`make fmt` and re-stage. `make check` is the full gate (lint, typecheck, alembic check, tests).

### Tests and their databases
- `make check` needs the services of `make up` (or `make up-lite`) and writes one log per run to
  `.check-logs/` (git-ignored; `latest.log` is the last one): commit, tree, dirty or not, exit
  code and duration per stage. The last line starts with `PASS` or `FAIL`; without it the run was
  interrupted. Connection strings and the secrets of `.env` are removed from it.
- `make test` runs the tests in parallel (`TEST_WORKERS=N`; default one per core, at most 12).
  Every worker has its own databases, cloned from a template that `scripts/test_db.py` builds from
  the migrations. The dev database `harborline` is never used: a run that cannot reach its own
  databases stops.
- `make test-only T="tests/integration/test_db.py -k name"` runs some tests in one process. A
  plain `pytest` also works for tests that need no database; the others fail.
- `make migrate` is the only target that migrates the dev database.
- **A second git worktree:** `git worktree add ../other -b branch`, then in it `make sync` and
  `make link-env` (its `.env` becomes a link to the main one). `make check` can run in both at the
  same time. `make env`, `make up` and `make demo` refuse there: run them in the main worktree.
  Before `git worktree remove`: `make test-db-clean`.

The API refuses to start without `EMAIL_WEBHOOK_SECRET` (at least 32 bytes, no default);
`make env` generates one into `.env`. To feed an email to a running API:
`uv run python scripts/send_eml.py tests/fixtures/eml/order_status_new.eml --url http://127.0.0.1:18000`
(signs the file and posts it to `/v1/inbound/email/generic`).

## Local ERP (Odoo 19) — bootstrap and API-key rotation
- `make up` starts the dev stack including Odoo (compose profile `erp`); `make up-lite` starts
  it without Odoo (use `ERP_ADAPTER=fake`).
- `make odoo-bootstrap` installs the Odoo modules, creates the integration user
  `svc_support_agent` and issues its JSON-2 API key into `.secrets/odoo_api_key`
  (git-ignored, mode 600; expiry in `.secrets/odoo_api_key.expires`). Keys last 90 days.
- **Rotation:** run `make odoo-bootstrap` again — it revokes the previous key and writes a new
  one. `/readyz` turns `degraded` when the key expires in under 14 days and `not_ready` once it
  is missing or expired (only when `ERP_ADAPTER=odoo`).
- `make odoo-snapshot` refreshes `specs/001-support-agent/contracts/odoo-fields.snapshot.json`
  (field names are checked against it, never against memory).

## Seed data and fast resets
- `make seed` (needs `make up`): downloads the pinned datasets, builds `data/build/*.jsonl`,
  renders the demo PDFs, seeds Odoo and logistics-mock, writes `data/seed_manifest.json`
  (identical on every run) and snapshots Odoo to `data/snapshots/` (git-ignored).
- `make reset-odoo`: restores that snapshot in under a minute, upgrades the `harborline_trade`
  addon to the checked-out code (the dump holds the addon version it was made with), restarts
  Odoo and re-issues the API key.
- **Dump guard.** `make dump` (also the last step of `make seed`) only snapshots a database in
  the fresh-seed state: `make seed` refuses a non-empty database (`--require-empty`, points at
  `make odoo-fresh`) and, after seeding, writes a marker holding a fingerprint of the seeded
  tables in `$ODOO_DB` (`data/snapshot_guard.py`); `make dump` recomputes the fingerprint and
  refuses on a mismatch or a missing marker. `make seed-fixtures` and `make test-odoo` clear the
  marker, because they change the data. To get a dumpable database again:
  `make odoo-fresh && make seed`. Seed and guard failures print one line
  (`seed: error: …` / `snapshot guard: …`), never a traceback.
- `make odoo-fresh`: drops and recreates an empty Odoo database and bootstraps it. Run it
  before a full `make seed` (a reproducible seed starts from empty); the seed itself takes
  roughly 20–25 minutes, so day to day use `make reset-odoo`.
- **Trade-off — historical delivery states are written directly.** To keep the seed fast, the
  seeder writes the delivery state of historical orders straight into `stock.picking` /
  `stock.move` (assigned or done, with the first departure date) instead of reserving and
  validating stock through the ORM (≈ 0.8 s per order). Seeded history therefore has no stock
  quants or valuation entries. Live flows (cancel, return/RMA) still use the ORM, and
  `make test-odoo` runs a return and a cancel on seeded historical orders to prove they work.
- `make test-odoo`: reset → seed the feature fixtures (`tests/fixtures/erp`) → contract suite
  and `@odoo` scenarios against the real Odoo.

## Evals and live model calls
- `make eval`: offline. Replays every registered eval suite from the committed cassettes
  (`evals/cassettes/`) and writes `evals/reports/<date>.md`. A request without a cassette is a
  failure that names the case and the command to re-record it.
- `make test-live SUITE=<suite>`: the only command that calls a real model, on demand (never
  CI). It needs `ANTHROPIC_API_KEY` in `.env` (placed by the owner) and records only the
  missing cassettes, each call behind the committed cost ledger (`evals/ledger/`: verified
  price table, USD 0.25 per run, USD 1.00 for M3, USD 20 for the project). Mechanics: plan §12.

## Datasets and licenses
This is a non-commercial portfolio project. **No dataset is redistributed in this repository:**
`data/raw/` and `data/build/` are git-ignored, and `make seed` downloads the pinned sources
(checksums in `data/sources.yaml`) onto your machine. The sources and their licenses
(including Online Retail II, CC BY 4.0, and the CC BY-NC dataset D3, which is fine for
non-commercial use) are recorded with retrieval dates and hashes in
[`data/licenses/REPORT.md`](../data/licenses/REPORT.md); regenerate with
`uv run python data/licenses/check.py`. Customer names, emails and documents in the seeded
data are synthetic (`.example` domains).

**Attribution (CC BY 4.0).** Online Retail II, Daqing Chen, UCI Machine Learning Repository
(CC BY 4.0), https://doi.org/10.24432/C5CG6D
