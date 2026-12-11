# Spec changelog

## v1.1.1 — 2026-12-10 (M0)
- plan.md §2/§2.1: Valkey 9 instead of 8 (researched); Chainguard MinIO build (MinIO CE archived);
  ClickHouse recorded as an observability-only exception for Langfuse v4 (compose profile `obs`);
  arq ⇒ redis-py < 6 constraint recorded.
- plan.md §2.1: TEI services in compose profile `rag` (off by default, `make up-rag`; default from
  M4) with `mem_limit`.

## v1.1 — 2026-12-10
- System of record changed from a self-designed `erp-mock` to **Odoo 19 Community** (JSON-2 API,
  small `harborline_trade` addon). New contract: `contracts/erp-integration.md`.
- Logistics split into `services/logistics-mock` using **DCSA Track & Trace 2.2** event codes.
- Online Retail II is now only a source of seed values (prices × inflation factor), loaded into Odoo.
- New `ErpGateway` port with `FakeErpAdapter` (CI) and `OdooAdapter` (nightly); commerce-mcp adds
  idempotency, approval tokens, per-order locks and `write_date` version checks that Odoo lacks.
- Added US-13, FR-TL-04, risks B12–B14 and C11–C12, eval layer L-erp, `12_erp_integration.feature`.
- Constitution 1.1.0 (Principle X exception for the ERP database). Tasks M1/M2/M9 rewritten.

## v1.0 — 2026-12-09
- Initial spec.
