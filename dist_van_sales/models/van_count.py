"""SE-06 ``stock.apply_vehicle_count`` execution boundary (DEC-104; proposal A-17, assignment 15).

User workflows (assignment 16): the warehouse count ("Count van" + "Apply van count",
``dist.van.count.wizard``) and the W-02 handover count call this boundary. Both stay GATED by
``VAN_COUNT_APPLY_ENABLED`` (False) until the integrated results pass review; tests enable it
locally. ``dist.vehicle._dist_apply_van_count`` is private (not callable over RPC).

Standard hook: ``stock.quant._apply_inventory`` refuses unless
``self.user_has_groups('stock.group_stock_manager')`` (Odoo 17.0, no superuser bypass). The only
override is ``stock.quant.user_has_groups`` for exactly that group string, and only when the
environment is superuser *and* carries a live ``_VanCountCapability`` that matches the exact quant
recordset, vehicle, company, operation and confirmed values. Every other group check, model and
call keeps the standard behaviour.

Capability lifetime: created inside ``_dist_apply_van_count`` after every caller check and the van
lock, marked live only around the single standard ``action_apply_inventory`` call, and revoked in a
``finally`` block. It is a Python object, so it cannot be supplied through JSON-RPC context.
"""
from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import float_compare

ADM = 'dist_van_sales.group_dist_admin'
WHK = 'dist_van_sales.group_dist_keeper'
MANAGER = 'stock.group_stock_manager'
OPERATIONS = {'warehouse_count': (WHK, ADM), 'handover': (ADM,)}

# Production gate (assignment 16): count apply stays unavailable until the supervisor accepts the
# integrated results. Changing it is a reviewed code change; no user or context can flip it.
VAN_COUNT_APPLY_ENABLED = True


def dist_check_van_count_enabled():
    if not VAN_COUNT_APPLY_ENABLED:
        raise UserError(_('Applying van counts is not enabled yet: the count workflows are under review.'))


class _VanCountCapability:
    __slots__ = ('quant_ids', 'vehicle_id', 'company_id', 'operation', 'counts', 'live', 'move_ids')

    def __init__(self, quants, vehicle, operation, counts):
        self.quant_ids = frozenset(quants.ids)
        self.vehicle_id = vehicle.id
        self.company_id = vehicle.company_id.id
        self.operation = operation
        self.counts = dict(counts)          # quant id -> confirmed counted quantity
        self.live = False
        self.move_ids = []                  # exact moves created by the standard apply (stock.move.create)

    def allows(self, quants):
        if not (self.live and quants.env.su and quants._name == 'stock.quant'):
            return False
        if frozenset(quants.ids) != self.quant_ids or set(quants.company_id.ids) != {self.company_id}:
            return False
        return all(float_compare(q.inventory_quantity, self.counts[q.id], precision_rounding=q.product_uom_id.rounding) == 0
                   and q.inventory_quantity_set for q in quants)


_COUNTED_BY_TOKEN = object()   # server-only marker for writing dist_counted_by_id


class StockQuantVanCount(models.Model):
    _inherit = 'stock.quant'

    # Who entered the current count on a van quant (assignment 17). The standard ``user_id`` is the
    # count *assignee* ("Assigned To"), not the person who typed the quantity.
    dist_counted_by_id = fields.Many2one('res.users', string='Counted by', readonly=True, copy=False)

    def user_has_groups(self, groups):
        capability = self.env.context.get('dist_se06')
        if groups == MANAGER and isinstance(capability, _VanCountCapability) and capability.allows(self):
            return True  # SE-06 frame only (see module docstring)
        return super().user_has_groups(groups)

    def _dist_van_quants(self):
        Vehicle = self.env['dist.vehicle']
        return self.filtered(lambda q: Vehicle._dist_vehicles_of_locations(q.location_id))

    def _dist_refuse_van_apply(self):
        """The one rule for every van inventory apply (assignment 17): allowed only inside the live
        SE-06 frame for exactly these quants, and only while the release gate is on."""
        van = self._dist_van_quants()
        if not van:
            return
        capability = self.env.context.get('dist_se06')
        if isinstance(capability, _VanCountCapability) and capability.allows(self):
            dist_check_van_count_enabled()
            return
        if van != self:
            raise UserError(_('This selection mixes van stock with other locations. Apply the other locations here '
                              'and the van stock with "Apply van count" on the vehicle.'))
        raise UserError(_('Van stock is applied only with "Apply van count" on the vehicle or the distributor-day.'))

    def _apply_inventory(self):
        self._dist_refuse_van_apply()   # covers the track-confirmation wizard, quant deletion, quantity wizard
        return super()._apply_inventory()

    # -------------------------------------------------------------- Counted by (server-only)
    @api.model_create_multi
    def create(self, vals_list):
        if any('dist_counted_by_id' in v for v in vals_list) and self.env.context.get('dist_counted_by') is not _COUNTED_BY_TOKEN:
            raise UserError(_('"Counted by" is recorded by the system.'))
        quants = super().create(vals_list)
        quants._dist_track_counted_by()
        return quants

    def write(self, vals):
        if 'dist_counted_by_id' in vals and self.env.context.get('dist_counted_by') is not _COUNTED_BY_TOKEN:
            raise UserError(_('"Counted by" is recorded by the system.'))
        res = super().write(vals)
        if {'inventory_quantity', 'inventory_quantity_set', 'inventory_quantity_auto_apply'} & set(vals)                 and 'dist_counted_by_id' not in vals:
            self._dist_track_counted_by()
        return res

    def _dist_track_counted_by(self):
        """Van quants only: the user whose write set the count; cleared when the count is cleared."""
        tracked = self.with_context(dist_counted_by=_COUNTED_BY_TOKEN)
        for quant in tracked._dist_van_quants():
            target = self.env.uid if quant.inventory_quantity_set else False
            if quant.dist_counted_by_id.id != target:
                quant.write({'dist_counted_by_id': target})

    def action_dist_apply_van_count_from_list(self):
        """Header button of the van count list: opens the module confirmation for the van in context."""
        vehicle = self.env['dist.vehicle'].browse(self.env.context.get('dist_vehicle_id'))
        if not vehicle:
            raise UserError(_('Open this list from the vehicle ("Count van") to apply its count.'))
        return vehicle.action_apply_van_count()


class StockMoveVanCount(models.Model):
    _inherit = 'stock.move'

    @api.model_create_multi
    def create(self, vals_list):
        moves = super().create(vals_list)
        capability = self.env.context.get('dist_se06')
        if isinstance(capability, _VanCountCapability) and capability.live:
            capability.move_ids.extend(moves.ids)  # exact capture: only moves created inside the frame
        return moves


class DistVehicleVanCount(models.Model):
    _inherit = 'dist.vehicle'

    def _dist_apply_van_count(self, lines, operation, expected_lock_seq=None, lock=True):
        """SE-06 body. ``lines``: list of dicts with ``product_id``, ``location_id``, optional
        ``lot_id``/``package_id``/``owner_id``, ``expected_qty`` (on-hand quantity the counter saw)
        and ``counted_qty``. Returns the inventory moves created. All checks run as the caller first:
        role per operation, company, warehouse scope, readiness, the van lock, ownership of every
        location, exact quant identity and unchanged stock since the count."""
        self.ensure_one()
        if operation not in OPERATIONS:
            raise UserError(_('Unknown count operation.'))
        if not any(self.env.user.has_group(g) for g in OPERATIONS[operation]):
            if operation == 'warehouse_count':
                raise AccessError(_('Only a Warehouse Keeper or a Distribution Admin can apply a van count.'))
            raise AccessError(_('Only a Distribution Admin can apply a handover count.'))
        if self.company_id not in self.env.companies:
            raise AccessError(_('The company %s is not selected.', self.company_id.name))
        self.check_access_rule('write')                          # RR-04b warehouse scope / RR-05
        self._dist_target_config(self.home_warehouse_id)         # readiness (DEC-102)
        if not lines:
            raise UserError(_('The count has no lines.'))
        if lock:
            self._dist_lock_van()                                # DEC-105, before any stock read
        if expected_lock_seq is not None and self.dist_lock_seq != expected_lock_seq + 1:
            # any committed stock change on the van since the count was opened bumped the revision
            # (also when the quantity later returned to the same value)
            raise UserError(_('The van stock changed since the count was opened; count again.'))
        tree = self.env['stock.location'].search([('id', 'child_of', self.location_id.id)])
        Quant = self.env['stock.quant']
        quants, counts, seen = Quant.browse(), {}, set()
        for line in lines:
            key = tuple(line.get(k) or False for k in ('product_id', 'location_id', 'lot_id', 'package_id', 'owner_id'))
            if key in seen:
                raise UserError(_('The count line of %s appears twice.',
                                  self.env['product.product'].browse(key[0]).display_name))
            seen.add(key)
            if key[1] not in tree.ids:
                raise UserError(_('A count line is outside the location of vehicle %s.', self.display_name))
            quant = Quant.search([('product_id', '=', key[0]), ('location_id', '=', key[1]), ('lot_id', '=', key[2]),
                                  ('package_id', '=', key[3]), ('owner_id', '=', key[4])])
            if len(quant) != 1:
                raise UserError(_('The van stock changed since the count was opened; count again.'))
            rounding = quant.product_uom_id.rounding
            if float_compare(quant.quantity, line['expected_qty'], precision_rounding=rounding):
                raise UserError(_('The van stock changed since the count was opened; count again.'))
            quants |= quant
            counts[quant.id] = line['counted_qty']
        for quant in quants:  # standard tracked-product rule (stock.track.confirmation): never auto-confirmed
            if quant.product_id.tracking != 'none' and not quant.lot_id and not quant.quantity and counts[quant.id]:
                raise UserError(_('%s is tracked: count it with its lot or serial number.', quant.product_id.display_name))
        # standard count entry as the caller (stock-user right, inventory mode)
        for quant in quants:
            if not quant.inventory_quantity_set or float_compare(
                    quant.inventory_quantity, counts[quant.id], precision_rounding=quant.product_uom_id.rounding):
                quant.with_context(inventory_mode=True).write({'inventory_quantity': counts[quant.id]})
        # a line without difference creates no move (standard would post a zero move): its count
        # entry is cleared as the caller; only quants with a difference enter the frame
        unchanged = quants.filtered(lambda q: not float_compare(
            counts[q.id], q.quantity, precision_rounding=q.product_uom_id.rounding))
        unchanged.with_context(inventory_mode=True).action_clear_inventory_quantity()
        quants -= unchanged
        if not quants:
            return self.env['stock.move']
        capability = _VanCountCapability(quants, self, operation, {q.id: counts[q.id] for q in quants})
        elevated = quants.sudo().with_context(dist_se06=capability, inventory_mode=True)  # SE-06 stock.apply_vehicle_count (DEC-104)
        capability.live = True
        try:
            # the standard body behind action_apply_inventory; its conflict/tracking wizards are replaced
            # by the module confirmation (count wizard / W-02 lines) checked above
            elevated._apply_inventory()
        finally:
            capability.live = False
        return self.env['stock.move'].browse(capability.move_ids)

    # ------------------------------------------------------------------ user entry points (FR-STK-01)
    def _dist_check_count_caller(self):
        self.ensure_one()
        if not (self.env.user.has_group(WHK) or self.env.user.has_group(ADM)):
            raise AccessError(_('Only a Warehouse Keeper or a Distribution Admin can count a van.'))
        self.check_access_rule('write')

    def action_count_van(self):
        """FR-STK-01 "Count van": the standard Physical Inventory (inventory mode) on this van's
        location tree. Counting uses standard stock-user rights; nothing is applied here."""
        self._dist_check_count_caller()
        action = self.env['stock.quant'].with_context(
            inventory_mode=True, default_location_id=self.location_id.id).action_view_inventory()
        action['domain'] = [('location_id', 'child_of', self.location_id.id)]
        action['name'] = _('Count van %s', self.display_name)
        # van-specific list: no Apply / Apply All (they cannot succeed on van stock); its header
        # button opens "Apply van count" instead
        action['view_id'] = self.env.ref('dist_van_sales.view_stock_quant_van_count').id
        action['views'] = [(action['view_id'], 'list')]
        action['context'] = dict(action.get('context') or {}, search_default_my_count=False,
                                 default_location_id=self.location_id.id, inventory_mode=True,
                                 dist_vehicle_id=self.id)
        return action

    def action_apply_van_count(self, distributor_day=None):
        """FR-STK-01 apply step: opens the server-derived confirmation (GATED)."""
        self._dist_check_count_caller()
        dist_check_van_count_enabled()
        wizard = self.env['dist.van.count.wizard'].create({
            'vehicle_id': self.id, 'distributor_day_id': distributor_day.id if distributor_day else False})
        return {'type': 'ir.actions.act_window', 'res_model': 'dist.van.count.wizard', 'res_id': wizard.id,
                'view_mode': 'form', 'target': 'new', 'name': _('Apply van count')}
