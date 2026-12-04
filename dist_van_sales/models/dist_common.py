"""Shared helpers for module models (architecture §5).

``_SYSTEM_TOKEN`` is a module-private sentinel object passed in the context by action methods
that write server-owned fields. It is not JSON-serializable, so it cannot be forged over RPC.
It is NOT an elevation: ACL and record rules still apply to the caller.
"""
import time

from odoo import _, api, models
from odoo.exceptions import AccessError, UserError

_SYSTEM_TOKEN = object()

# NFR-REL-02 / DEC-113 (D-09): API request deadline and the longest single module lock wait.
API_DEADLINE_SECONDS = 30.0
API_LOCK_WAIT_SECONDS = 3.0


class DistServerBusy(Exception):
    """DEC-113 (D-09): the API request deadline has passed. Not an ``OperationalError``, so Odoo's
    request layer does not retry it; ``ir.http._handle_error`` answers 503 ``SERVER_BUSY``."""


def dist_state_label(record, field='state'):
    """NFR-USE-02 / Part 04: the translated label of a record's selection value, for guard messages that name the
    current state."""
    record.ensure_one()
    value = record[field]
    return dict(record._fields[field]._description_selection(record.env)).get(value) or value or '-'


def dist_api_deadline():
    """The deadline (``time.monotonic()``) of the current API request, or None outside the API."""
    try:
        from odoo.http import request
        return getattr(request, '_dist_api_deadline', None) if request else None
    except RuntimeError:
        return None


def dist_lock_wait(cr):
    """NFR-REL-02 (DEC-113): before a module row lock of an API request, wait at most
    min(3 s, deadline − now); after the deadline the request ends as 503. Backend requests keep
    the standard wait."""
    deadline = dist_api_deadline()
    if deadline is None:
        return
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise DistServerBusy()
    millis = max(100, int(min(API_LOCK_WAIT_SECONDS, remaining) * 1000))
    cr.execute('SET LOCAL lock_timeout = %s', ['%dms' % millis])   # NFR-REL-02: a setting, not a write


def dist_norm(value):
    if isinstance(value, models.BaseModel):
        return value.id or False
    if isinstance(value, (list, tuple)) and not value:
        return False
    return value or False


# NFR-AUD-01: module documents and master data inherit mail.thread with tracked state, amounts and approvals.
class DistProtectedMixin(models.AbstractModel):
    _name = 'dist.protected.mixin'
    _description = 'Distribution: server-owned field protection'

    # fields written only by module actions / system paths (FLD-02 pattern)
    _dist_protected_fields = ()

    def _dist_system(self):
        return self.with_context(dist_system_write=_SYSTEM_TOKEN)

    def _dist_is_system(self):
        return self.env.su or self.env.context.get('dist_system_write') is _SYSTEM_TOKEN

    def _dist_field_label(self, names):
        labels = self.fields_get(list(names), ['string'])
        return ', '.join(labels[n]['string'] for n in names)

    def _dist_check_protected_create(self, vals_list, fields=None):
        """Refuse non-default values of protected fields on create, including values Odoo would
        fill in through default_get (context and user defaults)."""
        if self._dist_is_system():
            return
        self.check_access_rights('create')  # rights first
        names = fields if fields is not None else self._dist_protected_fields
        for vals in vals_list:
            absent = [n for n in names if n not in vals]
            filled = self.default_get(absent) if absent else {}
            changed = []
            for name in names:
                value = vals[name] if name in vals else filled.get(name, False)
                field = self._fields[name]
                canonical = field.default(self.browse()) if field.default else False
                if dist_norm(value) != dist_norm(canonical):
                    changed.append(name)
            if changed:
                raise UserError(_('These fields are set by the system only: %s', self._dist_field_label(changed)))

    def _dist_check_protected_write(self, vals, fields=None):
        if self._dist_is_system():
            return
        self.check_access_rights('write')  # rights first: callers without write get AccessError
        names = [n for n in (fields if fields is not None else self._dist_protected_fields) if n in vals]
        if not names:
            return
        changed = []
        for name in names:
            field = self._fields[name]
            for rec in self:
                current = rec[name]
                new = vals[name]
                if field.type in ('many2many', 'one2many'):
                    changed.append(name)
                    break
                if dist_norm(current) != dist_norm(new):
                    changed.append(name)
                    break
        if changed:
            raise UserError(_('These fields are set by the system only: %s', self._dist_field_label(changed)))

    # NFR-SEC-06: access is groups, ACLs, record rules and these method checks (Part 08), not hidden views.
    @api.model
    def _dist_check_groups(self, *xmlids, message=None):
        """FR-SEC-02 / IG-02: action rights checked in Python, also for RPC calls."""
        user = self.env.user
        if not any(user.has_group(x) for x in xmlids):
            raise AccessError(message or _('You are not allowed to perform this action.'))

    # DEC-105 / IG-05: the only tables whose lock revision may be incremented (fixed names).
    _DIST_VERSIONED_TABLES = ('dist_vehicle', 'dist_business_day', 'dist_distributor_day')

    def _dist_lock_versioned(self):
        """Versioned lock (architecture §6 rev 3, DEC-105): row lock on exactly these records in
        ascending id order, then increment ``dist_lock_seq`` on the same rows. A transaction whose
        snapshot predates a committed holder fails with SQLSTATE 40001 and is retried by Odoo's
        request layer with a fresh snapshot. Callers check access and scope before locking and
        re-check their mutable guards after it."""
        if not self:
            return
        table = self._table
        if table not in self._DIST_VERSIONED_TABLES:
            raise ValueError('versioned lock not allowed on %s' % table)
        ids = tuple(sorted(self.ids))
        self.env.flush_all()
        dist_lock_wait(self.env.cr)
        if table == 'dist_vehicle':
            self.env.cr.execute('SELECT id FROM dist_vehicle WHERE id IN %s ORDER BY id FOR UPDATE', [ids])
            self.env.cr.execute('UPDATE dist_vehicle SET dist_lock_seq = dist_lock_seq + 1 WHERE id IN %s', [ids])  # IG-05 DEC-105
        elif table == 'dist_business_day':
            self.env.cr.execute('SELECT id FROM dist_business_day WHERE id IN %s ORDER BY id FOR UPDATE', [ids])
            self.env.cr.execute('UPDATE dist_business_day SET dist_lock_seq = dist_lock_seq + 1 WHERE id IN %s', [ids])  # IG-05 DEC-105
        else:
            self.env.cr.execute('SELECT id FROM dist_distributor_day WHERE id IN %s ORDER BY id FOR UPDATE', [ids])
            self.env.cr.execute('UPDATE dist_distributor_day SET dist_lock_seq = dist_lock_seq + 1 WHERE id IN %s', [ids])  # IG-05 DEC-105
        # NFR-PER-05: under REPEATABLE READ the snapshot does not change after the lock (a concurrent change of these
        # rows raises 40001 above), so only the counter written here by raw SQL is stale in the cache
        self.invalidate_recordset(['dist_lock_seq'])

    def _dist_lock(self):
        """Row lock on the records of this model (IG-05: raw SQL only for row locks)."""
        if self.ids:
            dist_lock_wait(self.env.cr)
            self.env.cr.execute('SELECT id FROM %s WHERE id IN %%s ORDER BY id FOR UPDATE' % self._table, [tuple(self.ids)])
            self.invalidate_recordset()
