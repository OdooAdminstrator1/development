"""W-06 ``dist.correction.wizard``: corrections after Business Day close (FR-COR-01 … 05, BR-05, DEC-115 / D-16).

BR-05: a closed Business Day is never reopened; its mistakes are fixed with these correction documents on an open
day. INT-ODOO-01: the correction transfer is a standard ``stock.picking``; INT-ODOO-02: count corrections use the
standard inventory mode (SE-06 for vans).

Each type creates the standard document **as the caller**, with the caller's standard rights; the module sentinel
only lets W-06 set the correction links (X-07/X-09, X-10, X-11/X-15, X-23, X-24). No ``sudo()``.

| Type | Who (§8.5) | Document |
|---|---|---|
| extra_so | ADM, SUP | ordinary draft SO on the Distribution Customer, not a Day SO (D-16a) |
| credit_note | ACC | draft standard reversal of a posted Day SO invoice of the closed BD (D-16b) |
| transfer | ADM, SUP, WHK | draft internal transfer between a van, stock or the Delivery location of one warehouse (D-16c) |
| scrap | ADM, SUP, WHK | draft scrap; a van scrap keeps its reason and SUP/ADM validation (D-16c) |
| van_count | WHK, ADM | the van count confirmation; applied through SE-06, its moves marked X-24 (D-16d) |
| warehouse_count | users with the standard inventory-manager right | standard count apply in one warehouse location, moves marked X-24 (D-16d) |
| money | ACC | draft standard journal entry (D-16e) |

Every type: the closed BD is ``closed`` and readable, the hosting BD is an open BD of the same company (default the
latest, FR-COR-02) and is locked (DEC-105) so it cannot close meanwhile. Nothing is written on the closed BD or its
records (FR-COR-05).
"""
from odoo import _, _lt, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.addons.dist_van_sales.models.dist_common import dist_state_label

from ..models.corrections import _CountCapture
from ..models.dist_common import _SYSTEM_TOKEN

ADM = 'dist_van_sales.group_dist_admin'
SUP = 'dist_van_sales.group_dist_supervisor'
WHK = 'dist_van_sales.group_dist_keeper'
ACC = 'dist_van_sales.group_dist_accountant'
STOCK_MANAGER = 'stock.group_stock_manager'

TYPES = [('extra_so', _lt('Extra sales order')), ('credit_note', _lt('Credit note')), ('transfer', _lt('Internal transfer')),
         ('scrap', _lt('Scrap')), ('van_count', _lt('Van count correction')),
         ('warehouse_count', _lt('Warehouse count correction')), ('money', _lt('Money correction (journal entry)'))]


def _type_roles(env):
    """NFR-USE-02: the roles that may record each correction type (the same rule as ``_allowed_types``)."""
    return {
        'extra_so': _('a Supervisor or a Distribution Admin'),
        'transfer': _('a Supervisor, a Distribution Admin or a Warehouse Keeper'),
        'scrap': _('a Supervisor, a Distribution Admin or a Warehouse Keeper'),
        'van_count': _('a Warehouse Keeper or a Distribution Admin'),
        'warehouse_count': _('a Distribution Admin, a Supervisor or a Warehouse Keeper who is also an Inventory '
                             'Administrator'),
        'credit_note': _('an Accountant'),
        'money': _('an Accountant'),
    }


def _allowed_types(user):
    has = user.has_group
    allowed = set()
    if has(SUP) or has(ADM):
        allowed |= {'extra_so', 'transfer', 'scrap'}
    if has(WHK):
        allowed |= {'transfer', 'scrap'}
    if has(WHK) or has(ADM):
        allowed.add('van_count')
    if (has(ADM) or has(SUP) or has(WHK)) and has(STOCK_MANAGER):
        allowed.add('warehouse_count')
    if has(ACC):
        allowed |= {'credit_note', 'money'}
    return allowed


class DistCorrectionWizard(models.TransientModel):
    _name = 'dist.correction.wizard'
    _description = 'Record correction'

    @api.model
    def _selection_types(self):
        allowed = _allowed_types(self.env.user)
        return [(code, str(label)) for code, label in TYPES if code in allowed]

    correction_of_day_id = fields.Many2one('dist.business.day', string='Correction of', required=True, readonly=True,
                                           ondelete='cascade')
    company_id = fields.Many2one(related='correction_of_day_id.company_id')
    hosting_day_id = fields.Many2one('dist.business.day', string='Hosting Business Day',
                                     domain="[('state', '=', 'open'), ('company_id', '=', company_id)]")
    correction_type = fields.Selection('_selection_types', string='Correction')
    warehouse_id = fields.Many2one('stock.warehouse', domain="[('company_id', '=', company_id)]")
    location_id = fields.Many2one('stock.location', string='From / location')
    location_dest_id = fields.Many2one('stock.location', string='To')
    product_id = fields.Many2one('product.product', domain="[('type', '=', 'product')]")
    quantity = fields.Float(digits='Product Unit of Measure', default=1.0)
    scrap_reason_ids = fields.Many2many('dist.scrap.reason', string='Distribution scrap reasons')
    vehicle_id = fields.Many2one('dist.vehicle')
    invoice_id = fields.Many2one('account.move', string='Day SO invoice',
                                 domain="[('move_type', '=', 'out_invoice'), ('state', '=', 'posted'), ('company_id', '=', company_id)]")
    journal_id = fields.Many2one('account.journal', domain="[('type', '=', 'general'), ('company_id', '=', company_id)]")
    reason = fields.Char(string='Reason')

    # ------------------------------------------------------------------ checks
    @api.model
    def _dist_check_caller(self):
        user = self.env.user
        if not any(user.has_group(g) for g in (ADM, SUP, WHK, ACC)):
            raise AccessError(_('Corrections are recorded by a Distribution Admin, a Supervisor, a Warehouse Keeper or an '
                                'Accountant.'))

    @api.model
    def _dist_check_closed(self, bd):
        bd.ensure_one()
        bd.check_access_rule('read')
        if bd.company_id not in self.env.companies:
            raise AccessError(_('The company %s is not selected.', bd.company_id.name))
        if bd.state != 'closed':
            raise UserError(_('Corrections are recorded only for a closed Business Day (%(bd)s is %(state)s).',
                              bd=bd.name, state=dist_state_label(bd)))

    @api.model
    def _dist_default_hosting(self, bd):
        return self.env['dist.business.day'].search([('company_id', '=', bd.company_id.id), ('state', '=', 'open')],
                                                    order='date desc, id desc', limit=1)

    @api.model_create_multi
    def create(self, vals_list):
        self._dist_check_caller()
        for vals in vals_list:
            bd = self.env['dist.business.day'].browse(vals.get('correction_of_day_id'))
            self._dist_check_closed(bd)
            if not vals.get('hosting_day_id'):
                hosting = self._dist_default_hosting(bd)
                if not hosting:
                    raise UserError(_('No open Business Day can host the correction.'))        # FR-COR-02
                vals['hosting_day_id'] = hosting.id
        return super().create(vals_list)

    def _dist_check_scope(self, warehouse):
        user = self.env.user
        if warehouse.company_id != self.company_id:
            raise UserError(_('The warehouse must belong to the company of the Business Day.'))
        if user.dist_scoped_write and warehouse not in user.dist_allowed_warehouse_ids:
            raise AccessError(_('The warehouse %s is outside your access.', warehouse.display_name))

    def _dist_prepare(self):
        """Caller, type, closed and hosting BD; then the hosting BD lock (DEC-105) and its re-check."""
        self.ensure_one()
        self._dist_check_caller()
        if not self.correction_type:
            raise UserError(_('Choose the type of correction.'))
        if self.correction_type not in _allowed_types(self.env.user):
            raise AccessError(_('The correction type "%(type)s" needs: %(roles)s.',
                                type=str(dict(TYPES).get(self.correction_type, self.correction_type)),
                                roles=_type_roles(self.env).get(self.correction_type, '-')))
        closed, hosting = self.correction_of_day_id, self.hosting_day_id
        self._dist_check_closed(closed)
        if not hosting:
            raise UserError(_('No open Business Day can host the correction.'))
        hosting.check_access_rule('read')
        hosting._dist_lock_versioned()
        if hosting.state != 'open' or hosting.company_id != closed.company_id:
            raise UserError(_('The hosting Business Day must be an open Business Day of the same company.'))
        return closed, hosting

    def _dist_links(self, closed, hosting):
        return {'dist_business_day_id': hosting.id, 'dist_correction_of_day_id': closed.id}

    def _dist_form(self, record):
        return {'type': 'ir.actions.act_window', 'res_model': record._name, 'res_id': record.id, 'view_mode': 'form',
                'target': 'current'}

    def _dist_warehouse_tree(self, warehouse):
        return self.env['stock.location'].search([('id', 'child_of', warehouse.view_location_id.id)])

    # ------------------------------------------------------------------ action
    def action_confirm(self):
        closed, hosting = self._dist_prepare()
        system = {'dist_system_write': _SYSTEM_TOKEN}
        kind = self.correction_type
        note = _('Correction of %(closed)s, hosted on %(hosting)s.', closed=closed.name, hosting=hosting.name)
        if self.reason:
            note = '%s %s' % (note, self.reason)
        if kind == 'extra_so':
            if not self.warehouse_id:
                raise UserError(_('Choose the warehouse of the extra sales order.'))
            self._dist_check_scope(self.warehouse_id)
            company = closed.company_id
            order = self.env['sale.order'].with_context(**system).create(dict(self._dist_links(closed, hosting), **{
                'partner_id': company.dist_customer_id.id, 'pricelist_id': company.dist_pricelist_id.id,
                'warehouse_id': self.warehouse_id.id, 'company_id': company.id, 'dist_is_day_so': False,
                'origin': _('Correction of %s', closed.name), 'note': self.reason or False}))
            order = order.with_context(dist_system_write=False)
            order.message_post(body=note)
            return self._dist_form(order)
        if kind == 'credit_note':
            invoice = self.invoice_id
            day_sos = closed.sale_order_ids
            if not invoice or invoice.move_type != 'out_invoice' or invoice.state != 'posted' \
                    or not (invoice.invoice_line_ids.sale_line_ids.order_id & day_sos):
                raise UserError(_('Choose a posted invoice of a Day Sales Order of %s.', closed.name))
            reversal = self.env['account.move.reversal'].with_context(
                active_model='account.move', active_ids=invoice.ids).create({
                    'reason': self.reason or _('Correction of %s', closed.name), 'journal_id': invoice.journal_id.id,
                    'date': fields.Date.context_today(self)})
            before = invoice.reversal_move_id
            reversal.refund_moves()
            credit = (invoice.reversal_move_id - before).filtered(lambda m: m.state == 'draft')
            if len(credit) != 1:
                raise UserError(_('The credit note could not be prepared.'))
            credit.with_context(**system).write(self._dist_links(closed, hosting))
            credit.message_post(body=note)
            return self._dist_form(credit)
        if kind == 'transfer':
            warehouse = self.warehouse_id
            if not (warehouse and self.location_id and self.location_dest_id) or self.location_id == self.location_dest_id:
                raise UserError(_('Choose the warehouse and two different locations of it.'))
            self._dist_check_scope(warehouse)
            tree = self._dist_warehouse_tree(warehouse)
            if self.location_id not in tree or self.location_dest_id not in tree \
                    or {self.location_id.usage, self.location_dest_id.usage} != {'internal'}:
                raise UserError(_('Both locations must be internal locations of %s.', warehouse.display_name))
            picking = self.env['stock.picking'].with_context(**system).create(dict(self._dist_links(closed, hosting), **{
                'picking_type_id': warehouse.int_type_id.id, 'location_id': self.location_id.id,
                'location_dest_id': self.location_dest_id.id, 'company_id': closed.company_id.id,
                'dist_transfer_kind': 'correction', 'origin': _('Correction of %s', closed.name)}))
            picking = picking.with_context(dist_system_write=False)
            picking.message_post(body=note)
            return self._dist_form(picking)
        if kind == 'scrap':
            warehouse = self.warehouse_id
            if not (warehouse and self.location_id and self.product_id) or self.quantity <= 0:
                raise UserError(_('Choose the warehouse, the location, the product and a positive quantity.'))
            self._dist_check_scope(warehouse)
            if self.location_id not in self._dist_warehouse_tree(warehouse) or self.location_id.usage != 'internal':
                raise UserError(_('The location must be an internal location of %s.', warehouse.display_name))
            scrap = self.env['stock.scrap'].with_context(**system).create(dict(self._dist_links(closed, hosting), **{
                'product_id': self.product_id.id, 'product_uom_id': self.product_id.uom_id.id, 'scrap_qty': self.quantity,
                'location_id': self.location_id.id, 'company_id': closed.company_id.id, 'origin': closed.name,
                'dist_scrap_reason_ids': [(6, 0, self.scrap_reason_ids.ids)]}))
            scrap = scrap.with_context(dist_system_write=False)
            scrap.message_post(body=note)
            return self._dist_form(scrap)
        if kind == 'van_count':
            if not self.vehicle_id:
                raise UserError(_('Choose the vehicle.'))
            wizard = self.env['dist.van.count.wizard'].create({
                'vehicle_id': self.vehicle_id.id, 'correction_of_day_id': closed.id, 'hosting_day_id': hosting.id})
            return {'type': 'ir.actions.act_window', 'res_model': 'dist.van.count.wizard', 'res_id': wizard.id,
                    'view_mode': 'form', 'target': 'new', 'name': _('Apply van count (correction of %s)', closed.name)}
        if kind == 'warehouse_count':
            return self._dist_warehouse_count(closed, hosting, note)
        if kind == 'money':
            journal = self.journal_id
            if not journal or journal.type != 'general' or journal.company_id != closed.company_id or not self.reason:
                raise UserError(_('Choose a miscellaneous journal of the company and give the reason.'))
            entry = self.env['account.move'].with_context(**system).create(dict(self._dist_links(closed, hosting), **{
                'move_type': 'entry', 'journal_id': journal.id, 'company_id': closed.company_id.id,
                'date': fields.Date.context_today(self), 'ref': _('Correction of %(bd)s: %(reason)s', bd=closed.name,
                                                                   reason=self.reason)}))
            entry.message_post(body=note)
            return self._dist_form(entry)
        raise UserError(_('Unknown correction type.'))

    def _dist_warehouse_count(self, closed, hosting, note):
        """D-16d: the standard count apply as the caller (the standard inventory-manager right is required by
        ``stock.quant._apply_inventory``); the moves it creates are captured and marked X-24. Van locations are
        excluded: van counts go through SE-06 (van_count)."""
        warehouse, location = self.warehouse_id, self.location_id
        if not (warehouse and location):
            raise UserError(_('Choose the warehouse and the counted location.'))
        self._dist_check_scope(warehouse)
        if location not in self._dist_warehouse_tree(warehouse) or location.usage != 'internal':
            raise UserError(_('The location must be an internal location of %s.', warehouse.display_name))
        tree = self.env['stock.location'].search([('id', 'child_of', location.id)])
        if self.env['dist.vehicle']._dist_vehicles_of_locations(tree):
            raise UserError(_('Van stock is corrected with the van count correction.'))
        quants = self.env['stock.quant'].search([('location_id', 'in', tree.ids), ('inventory_quantity_set', '=', True)])
        if not quants:
            raise UserError(_('Nothing is counted in %s; count it first (Inventory › Physical Inventory).', location.display_name))
        capture = _CountCapture()
        capture.live = True
        try:
            quants.with_context(dist_count_correction=capture, inventory_mode=True)._apply_inventory()
        finally:
            capture.live = False
        moves = self.env['stock.move'].browse(capture.move_ids)
        moves.with_context(dist_system_write=_SYSTEM_TOKEN).write({'dist_correction_of_day_id': closed.id})
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'type': 'info', 'sticky': False, 'message': _('%(note)s Warehouse count correction: %(moves)s.', note=note,
                                                          moves=', '.join(moves.mapped('reference')) or _('no difference'))}}
