"""Append-only idempotency ledger (erp-integration.md §11).

Every gateway write helper runs its business logic through `_hl_run`, which inserts one row
per idempotency key in the same transaction as the write: the write and its row commit or roll
back together (one JSON-2 request = one transaction). A repeated key with the same payload hash
returns the stored result without writing; with another hash it is `idempotency_key_reuse`.

Concurrency: `pg_advisory_xact_lock` on the key serializes same-key calls. Odoo runs at
REPEATABLE READ, so a waiter whose snapshot predates the other commit cannot see the row; the
row is therefore inserted with `ON CONFLICT (key) DO NOTHING`, which PostgreSQL turns into a
serialization failure in that case, and Odoo's `retrying()` re-runs the whole request in a fresh
transaction that then finds the row. `fn` must therefore be safe to re-run from scratch (it is:
everything it did rolled back).

Append-only: no ACL row grants create/write/unlink; `write`/`unlink` raise even for sudo; a
trigger refuses UPDATE/DELETE in the database too. The superuser bypasses ACLs and record rules,
but not the overrides or the trigger. A future column added with a default needs the trigger
disabled in that migration.
"""

import json
import re

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import SQL

_HASH = re.compile(r"^[0-9a-f]{64}$")
_MAX_KEY = 200
_TRIGGER = "harborline_idempotency_log_append_only"


class HarborlineIdempotencyLog(models.Model):
    _name = "harborline.idempotency.log"
    _description = "Harborline idempotency ledger (append-only)"
    _order = "id desc"
    _rec_name = "key"

    key = fields.Char(required=True, readonly=True, index=True)
    operation = fields.Char(required=True, readonly=True)
    res_model = fields.Char(required=True, readonly=True)
    res_ids = fields.Text(required=True, readonly=True, help="JSON list of record ids")
    payload_hash = fields.Char(required=True, readonly=True, help="sha256 of the request")
    result = fields.Text(required=True, readonly=True, help="JSON result returned to the caller")

    _key_uniq = models.Constraint("UNIQUE (key)", "An idempotency key is recorded only once.")

    def init(self):
        self.env.cr.execute(
            SQL(
                """
                CREATE OR REPLACE FUNCTION %(fn)s() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    RAISE EXCEPTION USING
                        MESSAGE = TG_OP || ' refused: the idempotency ledger is append-only',
                        ERRCODE = 'insufficient_privilege';
                END;
                $$;
                DROP TRIGGER IF EXISTS %(fn)s ON %(table)s;
                CREATE TRIGGER %(fn)s BEFORE UPDATE OR DELETE ON %(table)s
                    FOR EACH ROW EXECUTE FUNCTION %(fn)s();
                """,
                fn=SQL.identifier(_TRIGGER),
                table=SQL.identifier(self._table),
            )
        )

    def write(self, vals):
        raise AccessError(_("The idempotency ledger is append-only."))

    def unlink(self):
        raise AccessError(_("The idempotency ledger is append-only."))

    @api.model
    def _hl_run(self, *, key, payload_hash, operation, res_model, fn):
        """Run `fn() -> (res_ids, result_dict)` once per `key`; return its (stored) result."""
        if not isinstance(key, str) or not key.strip() or len(key) > _MAX_KEY:
            raise ValidationError(_("A valid idempotency_key is required."))
        if not isinstance(payload_hash, str) or not _HASH.match(payload_hash):
            raise ValidationError(_("payload_hash must be a sha256 hex digest."))
        cr = self.env.cr
        cr.execute(SQL("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", key))
        ledger = self.sudo()
        row = ledger.search([("key", "=", key)], limit=1)
        if row:
            if row.payload_hash != payload_hash:
                # Not translated: callers match on the code.
                raise ValidationError(
                    "idempotency_key_reuse: the key was already used with a different payload"
                )
            return json.loads(row.result)
        res_ids, result = fn()
        result_text = json.dumps(result, sort_keys=True)
        uid = self.env.uid
        cr.execute(
            SQL(
                """
                INSERT INTO %(table)s
                    (key, operation, res_model, res_ids, payload_hash, result,
                     create_uid, create_date, write_uid, write_date)
                VALUES (%(key)s, %(op)s, %(model)s, %(ids)s, %(hash)s, %(result)s,
                        %(uid)s, now() at time zone 'UTC', %(uid)s, now() at time zone 'UTC')
                ON CONFLICT (key) DO NOTHING
                RETURNING id
                """,
                table=SQL.identifier(self._table),
                key=key,
                op=operation,
                model=res_model,
                ids=json.dumps([int(i) for i in res_ids]),
                hash=payload_hash,
                result=result_text,
                uid=uid,
            )
        )
        if not cr.fetchone():
            # Only reachable outside REPEATABLE READ: the key was recorded concurrently.
            raise ValidationError("idempotency_key_conflict: retry the call with the same key")
        return json.loads(result_text)
