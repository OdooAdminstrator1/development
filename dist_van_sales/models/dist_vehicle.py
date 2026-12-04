from collections import defaultdict

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import float_is_zero

ADM = 'dist_van_sales.group_dist_admin'
FLD05_ALLOWED = {'default_template_id', 'alt_template_ids', 'notes'}


class DistVehicle(models.Model):
    """M-04 Vehicle (FR-VEH-01, FR-VEH-02, BR-24, FLD-05, SE-03 create, DEC-102 readiness consumer).

    Vehicle follow-up (assignment 15): archive (FR-VEH-03, BR-42) and home-warehouse change
    (FR-VEH-04) run under the versioned van lock with a quant-level zero-stock test (Q-VF-02);
    W-02 zero-stock reassignment is in ``wizards/vehicle_reassign.py``.

    Not available (reported, not hidden as no-ops):
    * archiving a vehicle that still has a distributor or a distributor-day that is not posted is
      refused by rule (Q-VF-03, DEC-107);
    * W-02 handover count (FR-VEH-08): waits for the reviewed SE-06 boundary (A-17);
    * plate change and unarchive (Q-06).
    """
    _name = 'dist.vehicle'
    _inherit = ['mail.thread', 'mail.activity.mixin', 'dist.protected.mixin']
    _description = 'Distribution Vehicle'
    _order = 'name'
    _dist_protected_fields = ('location_id', 'distributor_id', 'dist_lock_seq')

    name = fields.Char(required=True, tracking=True)
    plate_number = fields.Char(required=True, tracking=True)
    home_warehouse_id = fields.Many2one('stock.warehouse', required=True, tracking=True, index=True, check_company=True)
    # INT-API-05 /me: the warehouse name through the standard related read (no module elevation)
    home_warehouse_name = fields.Char(related='home_warehouse_id.name', string='Home warehouse name')
    location_id = fields.Many2one('stock.location', string='Van location record', required=True, readonly=True,
                                  ondelete='restrict', index=True)
    distributor_id = fields.Many2one('dist.distributor', readonly=True, tracking=True, index=True)
    default_template_id = fields.Many2one('dist.load.template', required=True, tracking=True, check_company=True,
                                          ondelete='restrict')
    alt_template_ids = fields.Many2many('dist.load.template', 'dist_vehicle_alt_template_rel', 'vehicle_id',
                                        'template_id', string='Alternative templates', check_company=True)
    van_qty_total = fields.Float(string='Van stock (total)', compute='_compute_van_stock', digits='Product Unit of Measure')
    van_has_stock = fields.Boolean(string='Has stock', compute='_compute_van_stock')
    van_location_display = fields.Char(string='Van location', compute='_compute_van_location_display')
    active = fields.Boolean(default=True, tracking=True)
    notes = fields.Text()
    # Lock revision (architecture §6 rev 3, P-S2-1): changed by _dist_lock_van only, never by users.
    dist_lock_seq = fields.Integer(string='Lock revision', readonly=True, copy=False, default=0)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company, index=True)

    _sql_constraints = [
        ('plate_company_uniq', 'unique(company_id, plate_number)', 'The plate number must be unique per company.'),
        ('distributor_uniq', 'unique(distributor_id)', 'This distributor already has a vehicle.'),  # NULLs allowed
    ]

    # ------------------------------------------------------------------ computes
    def _dist_van_quantities(self):
        """Per-product on-hand quantities in the vehicle location (children included). Positive and
        negative quants of a product offset each other; each product is rounded with its UoM."""
        self.ensure_one()
        qty = defaultdict(float)
        if self.location_id:
            for quant in self.env['stock.quant'].search([('location_id', 'child_of', self.location_id.id)]):
                qty[quant.product_id] += quant.quantity
        return {p: q for p, q in qty.items() if not float_is_zero(q, precision_rounding=p.uom_id.rounding)}

    # FR-SAL-04: available for sale = on hand minus the base quantities of non-cancelled pre-invoices not yet moved.
    def _dist_available_for_sale(self):
        """RPT-02 (assignment 17): on hand − Σ base quantities of non-cancelled pre-invoice lines of
        this vehicle's distributor-days whose ``sold`` transfer is not done (a day without a ``sold``
        transfer counts as not done). Units already moved to Delivery are not on hand; they come back
        only when a validated ``sold_reverse`` restores them."""
        self.ensure_one()
        available = dict(self._dist_van_quantities())
        days = self.env['dist.distributor.day'].search([('vehicle_id', '=', self.id), ('state', '!=', 'posted')])
        done = self.env['stock.picking'].search([('dist_distributor_day_id', 'in', days.ids), ('dist_transfer_kind', '=', 'sold'),
                                                 ('state', '=', 'done')]).mapped('dist_distributor_day_id')
        pending = days - done
        if pending:
            # NFR-PER-05: one aggregate instead of reading every line of the van's open days
            for product, qty in self.env['dist.pre.invoice.line']._read_group(
                    [('pre_invoice_id.distributor_day_id', 'in', pending.ids), ('pre_invoice_id.state', '!=', 'cancelled')],
                    ['product_id'], ['qty_base:sum']):
                available[product] = available.get(product, 0.0) - (qty or 0.0)
        return available

    def _dist_nonzero_quants(self):
        """Q-VF-02: quants of the vehicle location tree whose quantity is not zero at the product's
        UoM rounding. Offsetting quants (+2 lot L1 / −2 lot L2) are both returned: they do not make
        an empty van."""
        self.ensure_one()
        quants = self.env['stock.quant'].search([('location_id', 'child_of', self.location_id.id)])
        return quants.filtered(lambda q: not float_is_zero(q.quantity, precision_rounding=q.product_uom_id.rounding))

    def _dist_lock_and_check_empty(self, message):
        """Van lock (DEC-105), then the quant-level zero test on fresh data. ``message`` takes
        %(vehicle)s and %(qty)s."""
        self.ensure_one()
        self._dist_lock_van()
        quants = self._dist_nonzero_quants()
        if quants:
            raise UserError(message % {'vehicle': self.display_name,
                                       'qty': ', '.join('%s %s' % (q.quantity, q.product_id.display_name) for q in quants)})

    def _dist_active_distributor_days(self):
        """Distributor-days of this vehicle in Open or Closing (any Business Day)."""
        return self.env['dist.distributor.day'].search([('vehicle_id', 'in', self.ids), ('state', 'in', ('open', 'closing'))])

    @api.depends('location_id')
    def _compute_van_stock(self):
        for rec in self:
            quantities = rec._dist_van_quantities() if rec.location_id else {}
            rec.van_qty_total = sum(quantities.values())   # display total (M-04)
            rec.van_has_stock = bool(quantities)             # per-product zero test

    @api.depends('location_id', 'location_id.name', 'location_id.location_id', 'home_warehouse_id')
    def _compute_van_location_display(self):
        """F-S1-01 / Q-15: warehouse-qualified path from the hierarchy, e.g. ``DW1/Vehicles/ABC-123``.
        Standard ``stock.location`` naming is not changed."""
        for rec in self:
            loc = rec.location_id
            if not loc:
                rec.van_location_display = False
                continue
            parts = [loc.name]
            parent = loc.location_id
            while parent and parent != rec.home_warehouse_id.view_location_id.location_id:
                parts.append(parent.name)
                parent = parent.location_id
            rec.van_location_display = '/'.join(reversed(parts))

    @api.constrains('default_template_id', 'alt_template_ids')
    def _check_templates(self):
        """FR-VEH-02 / BR-24: the default template is not also an alternative."""
        for rec in self:
            if rec.default_template_id in rec.alt_template_ids:
                raise ValidationError(_('The default load template %(template)s of vehicle %(vehicle)s cannot also be an '
                                        'alternative template.', template=rec.default_template_id.display_name,
                                        vehicle=rec.display_name))

    # ------------------------------------------------------------------ create (SE-03)
    @api.model
    def _dist_target_config(self, warehouse):
        """DEC-102 / SET-W-05: the warehouse's configuration must exist, be active and be usable."""
        config = self.env['dist.warehouse.config'].with_context(active_test=False).search(
            [('warehouse_id', '=', warehouse.id)], limit=1)
        if not config:
            raise UserError(_('The warehouse %s has no distribution configuration.', warehouse.display_name))
        if not config.active:
            raise UserError(_('The distribution configuration of %s is archived; no vehicle can be added to it.',
                              warehouse.display_name))
        config._dist_check_initialized()
        return config

    @api.model_create_multi
    def create(self, vals_list):
        """FR-VEH-01 / SE-03 ``stock_config.vehicle_location``: checks as the caller first (create
        right, protected fields incl. defaults, SET-G-01, company, warehouse readiness), then the
        vehicle's own internal location is created and the vehicle saved in the same transaction;
        any failure leaves neither record."""
        self.check_access_rights('create')
        self._dist_check_protected_create(vals_list)
        for vals in vals_list:
            company = self.env['res.company'].browse(vals.get('company_id') or self.env.company.id)
            if company not in self.env.companies:
                raise AccessError(_('The company %s is not selected.', company.name))
            company._dist_check_settings(['dist_pricelist_id'])  # FR-SET-04 (Q-05)
            warehouse = self.env['stock.warehouse'].browse(vals.get('home_warehouse_id'))
            if not warehouse or warehouse.company_id != company:
                raise UserError(_('The home warehouse must belong to the company of the vehicle.'))
            warehouse.check_access_rule('read')
            config = self._dist_target_config(warehouse)
            if vals.get('default_template_id'):
                self._dist_check_template_active(vals['default_template_id'], creating=True)
            if not vals.get('plate_number'):
                raise UserError(_('The plate number is required.'))
            if 'location_id' not in vals:
                vals['location_id'] = self._dist_create_location(config, vals['plate_number']).id
        return super().create(vals_list)

    @api.model
    def _dist_check_template_active(self, template_id, creating=False):
        """FR-TPL-01 / DEC-119: an archived template cannot become a vehicle's default. The template row is read under
        a share lock as the caller (no elevation), so an archive by a concurrent transaction makes this one fail with a
        serialization error and the request is retried; SE-35 locks the vehicles from the other side."""
        template = self.env['dist.load.template'].with_context(active_test=False).browse(template_id)
        if creating:
            # DEC-120: a new vehicle is invisible to a concurrent archive's snapshot, so creation updates the template
            # row (coordination counter) and the later of the two transactions fails and is retried
            template._dist_lock_revision()
        else:
            template.check_access_rights('read')
            template.check_access_rule('read')                  # IG-05: access checked before the lock
            template.flush_recordset(['active'])
            self.env.cr.execute('SELECT id FROM dist_load_template WHERE id = %s FOR SHARE', [template.id])
        template.invalidate_recordset(['active'])
        if not template.active:
            raise UserError(_('The load template %s is archived; it cannot be the default template of a vehicle.',
                              template.display_name))

    @api.model
    def _dist_create_location(self, config, plate):
        """Body of SE-03 (create): one internal location named after the plate under the
        configuration's Vehicles location; all values built here."""
        if self.env['stock.location'].with_context(active_test=False).search_count(
                [('location_id', '=', config.vehicles_view_location_id.id), ('name', '=', plate)]):
            raise UserError(_('A location named %s already exists under the vehicles location.', plate))
        return self.env['stock.location'].sudo().create({  # SE-03 stock_config.vehicle_location (FR-VEH-01, DEC-101)
            'name': plate, 'usage': 'internal', 'location_id': config.vehicles_view_location_id.id,
            'company_id': config.company_id.id})

    # ------------------------------------------------------------------ write
    def write(self, vals):
        self._dist_check_protected_write(vals)
        if vals.get('default_template_id'):
            self._dist_check_template_active(vals['default_template_id'])
        if not self._dist_is_system():
            if not self.env.user.has_group(ADM):
                refused = set(vals) - FLD05_ALLOWED
                if refused:  # FLD-05
                    raise AccessError(_('You may change only the load templates and notes of a vehicle (%s refused).',
                                        self._dist_field_label(sorted(refused))))
            if 'plate_number' in vals and any(v.plate_number != vals['plate_number'] for v in self):
                raise UserError(_('The plate number cannot be changed: it names the vehicle location.'))
            if 'company_id' in vals and any(v.company_id.id != vals['company_id'] for v in self):
                raise UserError(_('The company of a vehicle cannot be changed.'))
            if 'active' in vals and vals['active'] and any(not v.active for v in self):
                raise UserError(_('Restoring an archived vehicle is not available.'))
            moving = 'home_warehouse_id' in vals and self.filtered(lambda v: v.home_warehouse_id.id != vals['home_warehouse_id'])
            archiving = 'active' in vals and not vals['active'] and self.filtered('active')
            if moving or archiving:
                self.check_access_rule('write')
            for vehicle in (moving or self.browse()):
                vehicle._dist_change_home_warehouse(vals['home_warehouse_id'])
            for vehicle in (archiving or self.browse()):
                vehicle._dist_archive()
        return super().write(vals)

    # ------------------------------------------------------------------ archive / re-parent (SE-03)
    def _dist_archive(self):
        """FR-VEH-03 / BR-42 / Q-VF-03 (DEC-107) / SE-03 archive, as an ADM caller (FLD-05 checked in
        write): van lock, zero stock on fresh data, no distributor, no unposted distributor-day,
        ownership; then only the vehicle's own location is archived. History rows are kept."""
        self.ensure_one()
        self._dist_lock_and_check_empty(_('Vehicle %(vehicle)s still has stock in its location (%(qty)s); '
                                          'archive is possible only with zero stock.'))
        if self.distributor_id:
            raise UserError(_('Vehicle %(vehicle)s is assigned to %(distributor)s; unassign it with "Reassign" before '
                              'archiving it (DEC-107).', vehicle=self.display_name,
                              distributor=self.distributor_id.display_name))
        unposted = self.env['dist.distributor.day'].search([('vehicle_id', '=', self.id), ('state', '!=', 'posted')])
        if unposted:
            raise UserError(_('Vehicle %(vehicle)s has distributor-days that are not posted (%(days)s); finish them before '
                              'archiving it (DEC-107).', vehicle=self.display_name,
                              days=', '.join(unposted.mapped('name'))))
        self._dist_check_location_owned()
        self._dist_archive_location()

    def _dist_change_home_warehouse(self, warehouse_id):
        """FR-VEH-04 / SE-03 re-parent, as an ADM caller: van lock, zero stock, no Open/Closing day of
        this vehicle (locked after the vehicle), target configuration usable and of the same company,
        ownership; then only the parent of the vehicle's own location changes. Existing days keep
        their snapshots (BR-41)."""
        self.ensure_one()
        warehouse = self.env['stock.warehouse'].browse(warehouse_id)
        if not warehouse or warehouse.company_id != self.company_id:
            raise UserError(_('The home warehouse must belong to the company of the vehicle.'))
        warehouse.check_access_rule('read')
        self._dist_lock_and_check_empty(_('Vehicle %(vehicle)s still has stock in its location (%(qty)s); the home '
                                          'warehouse can change only with zero stock.'))
        days = self._dist_active_distributor_days() | self._dist_unsent_sale_days()
        days._dist_lock_versioned()
        days = self._dist_active_distributor_days()
        if days:
            raise UserError(_('Vehicle %(vehicle)s has an open or closing distributor-day (%(days)s); the home '
                              'warehouse cannot change.', vehicle=self.display_name, days=', '.join(days.mapped('name'))))
        self._dist_check_reparent_in_transit()
        config = self._dist_target_config(warehouse)
        self._dist_check_location_owned()
        self._dist_move_location(config)

    def _dist_unsent_sale_days(self):
        """FR-VEH-04 (a) (DEC-116, D-24): distributor-days of this vehicle that are not Posted, in any Business Day,
        whose non-cancelled pre-invoice lines are not yet moved by a completed ``sold`` transfer (RPT-02)."""
        self.ensure_one()
        days = self.env['dist.distributor.day'].search([('vehicle_id', '=', self.id), ('state', '!=', 'posted')])
        if not days:
            return days
        done = self.env['stock.picking'].search([('dist_distributor_day_id', 'in', days.ids), ('dist_transfer_kind', '=', 'sold'),
                                                 ('state', '=', 'done')]).mapped('dist_distributor_day_id')
        pending = days - done
        if not pending:
            return pending
        groups = self.env['dist.pre.invoice.line']._read_group(
            [('pre_invoice_id.distributor_day_id', 'in', pending.ids), ('pre_invoice_id.state', '!=', 'cancelled')],
            ['pre_invoice_id'], ['qty_base:sum'])
        with_qty = {invoice.distributor_day_id.id for invoice, qty in groups if qty}
        return pending.filtered(lambda d: d.id in with_qty)

    def _dist_open_van_transfers(self):
        """FR-VEH-04 (b) (DEC-116, D-24): transfers from or to the vehicle location tree that are not Done or
        Cancelled, with or without moves, and moves of such a state without a transfer."""
        self.ensure_one()
        tree = [('location_id', 'child_of', self.location_id.id), ('location_dest_id', 'child_of', self.location_id.id)]
        open_state = [('state', 'not in', ('done', 'cancel'))]
        pickings = self.env['stock.picking'].search(open_state + ['|'] + tree)
        moves = self.env['stock.move'].search(open_state + ['|'] + tree)
        return pickings | moves.picking_id, moves.filtered(lambda m: not m.picking_id)

    def _dist_check_reparent_in_transit(self):
        """FR-VEH-04 (a)+(b) under the vehicle and distributor-day locks (DEC-116). Only ADM changes the home
        warehouse, and ADM reads every distributor-day and transfer of its company (X-02a unscoped; the transfers of a
        van location belong to the vehicle's company), so the caller's own reads are complete: no elevated read."""
        days = self._dist_unsent_sale_days()
        if days:
            raise UserError(_('Vehicle %(vehicle)s has sales not yet transferred on distributor-day(s) %(days)s; the home '
                              'warehouse can change only after their sold transfers are done.',
                              vehicle=self.display_name, days=', '.join(days.mapped('name'))))
        pickings, moves = self._dist_open_van_transfers()
        if pickings or moves:
            names = pickings.mapped('name') + moves.mapped('reference')
            raise UserError(_('Vehicle %(vehicle)s has transfers from or to its location that are not done or cancelled '
                              '(%(names)s); validate or cancel them before changing the home warehouse.',
                              vehicle=self.display_name, names=', '.join(n or '' for n in names)))

    def _dist_check_location_owned(self):
        if self.location_id.dist_vehicle_id != self:
            raise UserError(_('The location of vehicle %s is not owned by it.', self.display_name))

    def _dist_archive_location(self):
        """Body of SE-03 (archive): archives only this vehicle's own location."""
        location = self.location_id.sudo()  # SE-03 stock_config.vehicle_location (FR-VEH-03, DEC-101)
        location.write({'active': False})

    def _dist_move_location(self, config):
        """Body of SE-03 (re-parent): only the parent of this vehicle's own location changes."""
        location = self.location_id.sudo()  # SE-03 stock_config.vehicle_location (FR-VEH-04, DEC-101)
        location.write({'location_id': config.vehicles_view_location_id.id})

    def unlink(self):
        raise UserError(_('Vehicles cannot be deleted.'))

    def _dist_lock_van(self):
        """Versioned van stock lock (P-S2-1, DEC-105): see dist.protected.mixin._dist_lock_versioned."""
        self._dist_lock_versioned()

    @api.model
    def _dist_vehicles_of_locations(self, locations):
        """Vehicles whose own location contains any of ``locations`` (parent_path based)."""
        vehicles = self.browse()
        if not locations:
            return vehicles
        van_locations = self.env['stock.location'].with_context(active_test=False).search(
            [('dist_vehicle_id', '!=', False), ('id', 'parent_of', locations.ids)])
        return van_locations.mapped('dist_vehicle_id').with_env(self.env)

    def action_topup(self):
        """FR-LD-01: W-01 from the vehicle (choose an open BD; the distributor-day is created on confirm)."""
        self.ensure_one()
        self.env['dist.topup.wizard']._dist_check(self)
        return {'type': 'ir.actions.act_window', 'res_model': 'dist.topup.wizard', 'view_mode': 'form', 'target': 'new',
                'name': _('Top-up'), 'context': dict(self.env.context, default_vehicle_id=self.id)}

    def action_open_reassign(self):
        """FR-VEH-05 / L-ACT-17: W-02, ADM only."""
        self.ensure_one()
        self.env['dist.vehicle.reassign.wizard']._dist_check_caller(self)
        return {'type': 'ir.actions.act_window', 'res_model': 'dist.vehicle.reassign.wizard', 'view_mode': 'form',
                'target': 'new', 'name': _('Reassign vehicle'), 'context': {'default_vehicle_id': self.id}}

    def action_open_van_stock(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': _('Van stock'), 'res_model': 'stock.quant',
                'view_mode': 'tree', 'domain': [('location_id', 'child_of', self.location_id.id)],
                'context': {'create': False}}
