from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.addons.dist_van_sales.models.dist_common import dist_state_label
from odoo.tools import float_compare

ADM = 'dist_van_sales.group_dist_admin'
WHK = 'dist_van_sales.group_dist_keeper'


class DistTopupWizard(models.TransientModel):
    """W-01 Top-up (FR-LD-01…05, SM-02-T01 via top-up, SET-W-05, DEC-102, BR-16). Creates one
    draft internal transfer home warehouse stock → van; validation is standard (FR-LD-06) under
    the stock guard and van lock."""
    _name = 'dist.topup.wizard'
    _description = 'Top-up'

    vehicle_id = fields.Many2one('dist.vehicle', required=True, readonly=True)
    business_day_id = fields.Many2one('dist.business.day', required=True,
                                      domain="[('state', '=', 'open'), ('company_id', '=', company_id)]")
    company_id = fields.Many2one(related='vehicle_id.company_id')
    template_id = fields.Many2one('dist.load.template', required=True)
    allowed_template_ids = fields.Many2many('dist.load.template', compute='_compute_allowed_template_ids')
    line_ids = fields.One2many('dist.topup.wizard.line', 'wizard_id', string='Lines')
    done = fields.Boolean(readonly=True)

    @api.depends('vehicle_id')
    def _compute_allowed_template_ids(self):
        for wiz in self:
            wiz.allowed_template_ids = wiz.vehicle_id.default_template_id | wiz.vehicle_id.alt_template_ids

    @api.model
    def _dist_check(self, vehicle, business_day=None):
        """Checks at opening and again at confirmation (as the caller)."""
        user = self.env.user
        if not (user.has_group(WHK) or user.has_group(ADM)):
            raise AccessError(_('Only a Warehouse Keeper or a Distribution Admin can top up a vehicle.'))
        vehicle.ensure_one()
        vehicle.company_id._dist_check_settings(['dist_pricelist_id'])
        vehicle.check_access_rule('write')  # RR-04b write scope (AUD never widens it)
        if not vehicle.active or not vehicle.distributor_id:
            raise UserError(_('The vehicle %s is archived or has no distributor.', vehicle.display_name))
        config = self.env['dist.warehouse.config'].with_context(active_test=False).search(
            [('warehouse_id', '=', vehicle.home_warehouse_id.id)], limit=1)
        if not config:
            raise UserError(_('The warehouse %s has no distribution configuration.', vehicle.home_warehouse_id.display_name))
        if not config.active:  # SET-W-05
            raise UserError(_('The distribution configuration of %s is archived; no top-up is possible.',
                              vehicle.home_warehouse_id.display_name))
        config._dist_check_initialized()  # DEC-102
        if business_day:
            if business_day.state != 'open':  # BR-06
                raise UserError(_('A top-up needs an open Business Day (%(bd)s is %(state)s).', bd=business_day.name,
                                  state=dist_state_label(business_day)))
            day = self.env['dist.distributor.day'].search([('business_day_id', '=', business_day.id),
                                                           ('distributor_id', '=', vehicle.distributor_id.id)])
            if day and day.state != 'open':  # FR-LD-01
                raise UserError(_('A top-up needs an Open distributor-day (%(day)s is %(state)s).', day=day.name,
                                  state=dist_state_label(day)))
        return config

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        vehicle = self.env['dist.vehicle'].browse(res.get('vehicle_id') or self.env.context.get('default_vehicle_id'))
        if not vehicle:
            return res  # checked again in action_confirm (vehicle is required)
        self._dist_check(vehicle)
        res.setdefault('template_id', vehicle.default_template_id.id)
        if not res.get('business_day_id'):
            bd = self.env['dist.business.day'].search([('state', '=', 'open'), ('company_id', '=', vehicle.company_id.id)],
                                                      order='date desc', limit=1)
            res['business_day_id'] = bd.id
        return res

    @api.onchange('template_id')
    def _onchange_template_id(self):
        """FR-LD-03: quantity = max(0, template qty − available van qty); zero lines not proposed."""
        if not self.template_id or not self.vehicle_id:
            return
        available = self.vehicle_id._dist_available_for_sale()  # FR-LD-03 / RPT-02
        lines = [(5, 0, 0)]
        for tl in self.template_id.line_ids:
            qty = tl.quantity - available.get(tl.product_id, 0.0)
            if float_compare(qty, 0.0, precision_rounding=tl.product_id.uom_id.rounding) > 0:
                lines.append((0, 0, {'product_id': tl.product_id.id, 'quantity': qty}))
        self.line_ids = lines

    @api.constrains('template_id', 'vehicle_id')
    def _check_template(self):
        for wiz in self:
            if wiz.template_id not in wiz.vehicle_id.default_template_id | wiz.vehicle_id.alt_template_ids:  # FR-LD-02
                raise UserError(_('Choose the default or an alternative template of the vehicle.'))

    # FR-LD-04: the keeper edits, removes or adds lines; closing the wizard creates nothing. BR-04: no guard on
    # other (pending) distributor-days or other open Business Days.
    def action_confirm(self):
        """FR-LD-05: one draft internal transfer, linked to the (ensured) distributor-day and BD."""
        self.ensure_one()
        if self.done:
            raise UserError(_('This top-up was already confirmed.'))
        vehicle = self.vehicle_id
        self._dist_check(vehicle, self.business_day_id)
        lines = self.line_ids.filtered(lambda l: float_compare(l.quantity, 0.0, precision_rounding=l.product_id.uom_id.rounding) > 0)
        if not lines:
            raise UserError(_('Add at least one line with a quantity.'))
        for line in lines:
            if line.product_id.type != 'product' or (line.product_id.company_id and line.product_id.company_id != vehicle.company_id):
                raise UserError(_('%s is not a storable product of this company.', line.product_id.display_name))
        day = self.env['dist.distributor.day']._dist_ensure(vehicle.distributor_id, self.business_day_id)
        vehicle._dist_lock_van()                    # DEC-105 order vehicle → day; the load moves take this lock (D-24)
        day._dist_lock_versioned()
        if day.state != 'open':
            raise UserError(_('A top-up needs an Open distributor-day (%(day)s is %(state)s).', day=day.name,
                              state=dist_state_label(day)))
        wh = vehicle.home_warehouse_id
        picking = self.env['stock.picking'].with_context(day._dist_system().env.context).create({
            'picking_type_id': wh.int_type_id.id, 'location_id': wh.lot_stock_id.id,
            'location_dest_id': day.vehicle_location_id.id, 'company_id': vehicle.company_id.id,
            'dist_transfer_kind': 'load', 'dist_distributor_day_id': day.id,
            'dist_business_day_id': day.business_day_id.id, 'origin': day.name,
            'move_ids': [(0, 0, {'name': l.product_id.display_name, 'product_id': l.product_id.id,
                                 'product_uom_qty': l.quantity, 'product_uom': l.product_id.uom_id.id,
                                 'location_id': wh.lot_stock_id.id, 'location_dest_id': day.vehicle_location_id.id})
                         for l in lines],
        })  # draft (FR-LD-05); links written through the system sentinel (not an elevation)
        self.done = True
        return {'type': 'ir.actions.act_window', 'res_model': 'stock.picking', 'res_id': picking.id,
                'view_mode': 'form', 'target': 'current'}


class DistTopupWizardLine(models.TransientModel):
    _name = 'dist.topup.wizard.line'
    _description = 'Top-up line'

    wizard_id = fields.Many2one('dist.topup.wizard', required=True, ondelete='cascade')
    product_id = fields.Many2one('product.product', required=True, domain="[('type', '=', 'product')]")
    quantity = fields.Float(digits='Product Unit of Measure')
    uom_id = fields.Many2one(related='product_id.uom_id')
