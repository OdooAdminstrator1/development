from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import float_compare

from ..models import van_count as se06
from ..models.dist_common import _SYSTEM_TOKEN

ADM = 'dist_van_sales.group_dist_admin'
WHK = 'dist_van_sales.group_dist_keeper'

# Server-only marker (assignment 17): a Python object cannot be supplied through RPC context, so
# only this module's code can create the snapshot lines or record the applied result.
_SNAPSHOT_TOKEN = object()


def _internal(env):
    return env.su or env.context.get('dist_count_snapshot') is _SNAPSHOT_TOKEN


class DistVanCountWizard(models.TransientModel):
    """FR-STK-01 warehouse count, apply step (SE-06, A-17). Counts are entered with the standard
    Physical Inventory ("Count van"); this confirmation lists, from the server, every counted quant
    of the van and applies exactly those values once. GATED (van_count.VAN_COUNT_APPLY_ENABLED).

    The snapshot (vehicle, day, revision, lines), the state, the applier and the moves are written
    only by this module's code; users cannot create, edit or delete them through the ORM or RPC.
    Transient records are visible only to the user who opened them (standard Odoo)."""
    _name = 'dist.van.count.wizard'
    _description = 'Apply van count'

    vehicle_id = fields.Many2one('dist.vehicle', required=True, readonly=True)
    distributor_day_id = fields.Many2one('dist.distributor.day', readonly=True)
    # W-06 van count correction (FR-COR-03, DEC-115 D-16d): the closed BD and the hosting open BD; the moves of the
    # apply carry X-24 (nothing is written on the closed BD)
    correction_of_day_id = fields.Many2one('dist.business.day', string='Correction of', readonly=True)
    hosting_day_id = fields.Many2one('dist.business.day', string='Hosting Business Day', readonly=True)
    lock_seq_at_open = fields.Integer(readonly=True)
    line_ids = fields.One2many('dist.van.count.wizard.line', 'wizard_id', readonly=True)
    state = fields.Selection([('draft', 'Draft'), ('done', 'Applied')], default='draft', readonly=True)
    move_ids = fields.Many2many('stock.move', string='Inventory moves', readonly=True)
    applied_by_id = fields.Many2one('res.users', string='Applied by', readonly=True)
    other_counter_ids = fields.Many2many('res.users', compute='_compute_other_counter_ids', string='Counted by others')

    @api.depends('line_ids.counted_by_id')
    def _compute_other_counter_ids(self):
        for wizard in self:
            wizard.other_counter_ids = wizard.line_ids.counted_by_id - wizard.create_uid

    @api.model
    def _dist_check_caller(self, vehicle):
        if not (self.env.user.has_group(WHK) or self.env.user.has_group(ADM)):
            raise AccessError(_('Only a Warehouse Keeper or a Distribution Admin can apply a van count.'))
        vehicle.ensure_one()
        vehicle.check_access_rule('write')
        if vehicle.company_id not in self.env.companies:
            raise AccessError(_('The company %s is not selected.', vehicle.company_id.name))

    @api.model
    def _dist_counted_quants(self, vehicle):
        return self.env['stock.quant'].search([('location_id', 'child_of', vehicle.location_id.id),
                                               ('inventory_quantity_set', '=', True)])

    @api.model
    def _dist_check_day(self, day, vehicle):
        if not day:
            return
        day.check_access_rule('read')
        if day.vehicle_id != vehicle or day.state == 'posted' or day.business_day_id.state == 'closed':
            raise UserError(_('The distributor-day %s does not accept a count of this vehicle.', day.name))

    @api.model
    def _dist_check_correction(self, closed, hosting, vehicle, day):
        """W-06 van count correction: a closed BD and an open hosting BD of the vehicle's company, no distributor-day."""
        if not (closed or hosting):
            return
        if not (closed and hosting) or day:
            raise UserError(_('A van count correction needs the closed and the hosting Business Day only.'))
        closed.check_access_rule('read')
        hosting.check_access_rule('read')
        if closed.state != 'closed' or hosting.state != 'open' or {closed.company_id, hosting.company_id} != {vehicle.company_id}:
            raise UserError(_('A van count correction needs a closed Business Day and an open hosting Business Day of '
                              'the company of the vehicle.'))

    @api.model_create_multi
    def create(self, vals_list):
        """Everything is derived on the server; client values (lines, state, moves, applier, revision,
        context defaults) are ignored."""
        prepared = []
        for vals in vals_list:
            vehicle = self.env['dist.vehicle'].browse(vals.get('vehicle_id') or self.env.context.get('default_vehicle_id'))
            self._dist_check_caller(vehicle)
            quants = self._dist_counted_quants(vehicle)
            if not quants:
                raise UserError(_('Vehicle %s has no counted quantities; use "Count van" first.', vehicle.display_name))
            day = self.env['dist.distributor.day'].browse(vals.get('distributor_day_id') or [])
            self._dist_check_day(day, vehicle)
            closed = self.env['dist.business.day'].browse(vals.get('correction_of_day_id') or [])
            hosting = self.env['dist.business.day'].browse(vals.get('hosting_day_id') or [])
            self._dist_check_correction(closed, hosting, vehicle, day)
            prepared.append({
                'correction_of_day_id': closed.id, 'hosting_day_id': hosting.id,
                'vehicle_id': vehicle.id, 'distributor_day_id': day.id, 'lock_seq_at_open': vehicle.dist_lock_seq,
                'state': 'draft', 'move_ids': [(6, 0, [])], 'applied_by_id': False,
                'line_ids': [(0, 0, {'quant_id': q.id, 'product_id': q.product_id.id, 'location_id': q.location_id.id,
                                     'lot_id': q.lot_id.id, 'package_id': q.package_id.id, 'owner_id': q.owner_id.id,
                                     'quantity': q.quantity, 'counted_qty': q.inventory_quantity,
                                     'counted_by_id': q.dist_counted_by_id.id, 'is_outdated': q.is_outdated})
                              for q in quants]})
        records = super(DistVanCountWizard, self.with_context(dist_count_snapshot=_SNAPSHOT_TOKEN)).create(prepared)
        return records.with_env(self.env)  # the marker never leaves this method

    def write(self, vals):
        if not _internal(self.env):
            raise UserError(_('The count confirmation cannot be edited; reopen it from the vehicle.'))
        return super().write(vals)

    def action_confirm(self):
        """Gate → caller → replay → van lock → unchanged van revision → every line re-verified on
        fresh data (same quant identity in this van, same saved count, still counted) → day link →
        SE-06 (exact quants) → state, applier, moves and audit note in the same transaction."""
        self.ensure_one()
        se06.dist_check_van_count_enabled()
        vehicle = self.vehicle_id
        self._dist_check_caller(vehicle)
        if not self.env.su and self.create_uid != self.env.user:   # Odoo 17 does not restrict transient records
            raise AccessError(_('Only the user who opened this count confirmation can apply it.'))
        if self.state == 'done':
            raise UserError(_('This count was already applied.'))
        if self.correction_of_day_id:                      # DEC-105 order: Business Day before vehicle
            self.hosting_day_id._dist_lock_versioned()
            self._dist_check_correction(self.correction_of_day_id, self.hosting_day_id, vehicle, self.distributor_day_id)
        vehicle._dist_lock_van()
        if vehicle.dist_lock_seq != self.lock_seq_at_open + 1:
            raise UserError(_('The van stock changed since the count was opened; count again.'))
        tree = self.env['stock.location'].search([('id', 'child_of', vehicle.location_id.id)])
        lines = []
        for line in self.line_ids:
            quant = line.quant_id.exists()
            rounding = line.product_id.uom_id.rounding
            same_identity = quant and (quant.product_id, quant.location_id, quant.lot_id, quant.package_id, quant.owner_id) == \
                (line.product_id, line.location_id, line.lot_id, line.package_id, line.owner_id)
            if not same_identity or quant.location_id not in tree or not quant.inventory_quantity_set or float_compare(
                    quant.inventory_quantity, line.counted_qty, precision_rounding=rounding):
                raise UserError(_('The counted quantities changed since this confirmation was opened; reopen it.'))
            lines.append({'product_id': line.product_id.id, 'location_id': line.location_id.id, 'lot_id': line.lot_id.id,
                          'package_id': line.package_id.id, 'owner_id': line.owner_id.id,
                          'expected_qty': line.quantity, 'counted_qty': line.counted_qty})
        if set(self._dist_counted_quants(vehicle).ids) != set(self.line_ids.quant_id.ids):
            raise UserError(_('The counted quantities changed since this confirmation was opened; reopen it.'))
        self._dist_check_day(self.distributor_day_id, vehicle)
        moves = vehicle._dist_apply_van_count(lines, 'warehouse_count', lock=False)
        if self.correction_of_day_id:                      # X-24 (DEC-115 D-16d = B)
            moves.with_context(dist_system_write=_SYSTEM_TOKEN).write({'dist_correction_of_day_id': self.correction_of_day_id.id})
        self.with_context(dist_count_snapshot=_SNAPSHOT_TOKEN).write(
            {'state': 'done', 'move_ids': [(6, 0, moves.ids)], 'applied_by_id': self.env.uid})
        counters = ', '.join(self.line_ids.counted_by_id.mapped('name')) or _('unknown')
        note = _('Van count applied by %(user)s (counted by %(counters)s): %(count)s line(s), inventory moves: %(moves)s.',
                 user=self.env.user.name, counters=counters, count=len(lines),
                 moves=', '.join(moves.mapped('reference')) or _('none'))
        vehicle.message_post(body=note)
        if self.distributor_day_id:
            self.distributor_day_id.message_post(body=note)
        return {'type': 'ir.actions.act_window_close'}


class DistVanCountWizardLine(models.TransientModel):
    _name = 'dist.van.count.wizard.line'
    _description = 'Apply van count line'

    wizard_id = fields.Many2one('dist.van.count.wizard', required=True, ondelete='cascade')
    quant_id = fields.Many2one('stock.quant', readonly=True)
    product_id = fields.Many2one('product.product', readonly=True)
    location_id = fields.Many2one('stock.location', readonly=True)
    lot_id = fields.Many2one('stock.lot', readonly=True)
    package_id = fields.Many2one('stock.quant.package', readonly=True)
    owner_id = fields.Many2one('res.partner', readonly=True)
    quantity = fields.Float(string='On hand when opened', readonly=True, digits='Product Unit of Measure')
    counted_qty = fields.Float(string='Counted', readonly=True, digits='Product Unit of Measure')
    counted_by_id = fields.Many2one('res.users', string='Counted by', readonly=True)
    difference = fields.Float(compute='_compute_difference', digits='Product Unit of Measure')
    is_outdated = fields.Boolean(string='Moved since counting', readonly=True)

    @api.depends('quantity', 'counted_qty')
    def _compute_difference(self):
        for line in self:
            line.difference = line.counted_qty - line.quantity

    @api.model_create_multi
    def create(self, vals_list):
        if not _internal(self.env):
            raise UserError(_('Count lines are created by the system only.'))
        return super().create(vals_list)

    def write(self, vals):
        if not _internal(self.env):
            raise UserError(_('Count lines cannot be edited.'))
        return super().write(vals)

    def unlink(self):
        if not _internal(self.env):
            raise UserError(_('Count lines cannot be deleted.'))
        return super().unlink()
