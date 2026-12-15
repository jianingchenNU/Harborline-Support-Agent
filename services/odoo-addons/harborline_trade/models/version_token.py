"""Integer version token (erp-integration.md §5, §10.1).

`write_date` is shared by all writes in one transaction and serialized to whole seconds, so it
cannot detect a concurrent change. `x_hl_version` is incremented atomically in SQL; callers
compare it for equality only (opaque token).

Core methods write the parent order while lines are created, written or copied, so a naive
per-`write()` bump would count one operation several times. Changes are therefore collected in
a per-thread *scope*: the outermost public call (create / write / unlink / copy) bumps each
changed record exactly once when it returns, after flushing pending recomputes (whose writes
belong to the same operation). Records created inside the same scope keep 1.
"""

import threading
from contextlib import contextmanager

from odoo import fields, models
from odoo.exceptions import ValidationError
from odoo.tools import SQL

_state = threading.local()


@contextmanager
def version_scope(env):
    """Collect version bumps; apply them once when the outermost scope exits normally.
    Bulk seeding (superuser + context `hl_skip_version`) bypasses it entirely: no bumps and no
    per-call flush, which otherwise makes confirming thousands of orders quadratic."""
    if env.su and env.context.get("hl_skip_version") is True:
        yield {"bump": {}, "created": {}}
        return
    outer = getattr(_state, "scope", None) is None
    if outer:
        _state.scope = {"bump": {}, "created": {}}
    scope = _state.scope
    try:
        yield scope
        if outer:
            # Run lazy recomputes now (e.g. sale.order.line price_unit after a qty change):
            # their writes belong to this operation and must not bump again later.
            env.flush_all()
    finally:
        if outer:
            _state.scope = None
    if outer:
        for model, ids in scope["bump"].items():
            ids = ids - scope["created"].get(model, set())
            if ids:
                env[model].browse(sorted(ids)).exists()._hl_bump_now()


class HarborlineVersioned(models.AbstractModel):
    _name = "harborline.versioned.mixin"
    _description = "Harborline integer version token"

    x_hl_version = fields.Integer(
        string="Version token", default=1, readonly=True, copy=False, required=True
    )

    def _hl_check_vals(self, vals):
        if "x_hl_version" in vals:
            raise ValidationError("x_hl_version is maintained by the system and cannot be written.")

    def _hl_skip_version(self):
        """Bulk seeding in `odoo shell` only: superuser env + context `hl_skip_version`.
        JSON-2 callers are never superuser, so they cannot skip the concurrency token."""
        return self.env.su and self.env.context.get("hl_skip_version") is True

    def _hl_mark_changed(self):
        """Record that these records changed (bumped once when the outermost scope ends)."""
        if self.ids and not self._hl_skip_version():
            with version_scope(self.env) as scope:
                scope["bump"].setdefault(self._name, set()).update(self.ids)

    def _hl_mark_created(self):
        if self.ids:
            with version_scope(self.env) as scope:
                scope["created"].setdefault(self._name, set()).update(self.ids)

    def _hl_bump_now(self):
        if not self.ids:
            return
        self.flush_recordset()
        self.env.cr.execute(
            SQL(
                "UPDATE %s SET x_hl_version = x_hl_version + 1 WHERE id IN %s",
                SQL.identifier(self._table),
                tuple(self.ids),
            )
        )
        self.invalidate_recordset(["x_hl_version"])
