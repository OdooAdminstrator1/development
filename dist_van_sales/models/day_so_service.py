"""Step 6 (assignment 21): Create Day SO (SM-02-T09, FR-SO-01…06, BR-13/14/18/19/21, SDD-02/07/08) and the
Business Day close (SM-01-T02, FR-BD-04, BR-01, DEC-106/107/110) behind its release switch.

Create Day SO, as the caller (SUP, ADM): candidates are the caller's readable Cleared days of the BD (RR-04a;
all warehouses for ADM). Lock: BD, then the candidate days ascending (both versioned, DEC-105). Guards are
re-read under the locks; days that changed are skipped. One draft Day SO per warehouse with lines per
(product, base unit price); the SO total must equal the pre-invoice total (FR-SO-04), otherwise nothing is
created (the ISSUE-28 remedy is not decided). No elevation.

Close (L2, Q-S6-02): caller (SUP, ADM) and BD read access → company coordination row (M-19) → BD (versioned)
→ guards → SE-07 close facts (the one elevated read: every blocker of that BD in all warehouses; details only
for blockers the caller can read, a generic count for the rest) → state ``closed``. Released only by
``DIST_BD_CLOSE_ENABLED`` after review of the exact candidate.
"""
from collections import OrderedDict

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from .dist_common import dist_state_label
from odoo.tools import float_is_zero

from .dist_distributor_day import DistDistributorDay
from .sale_order import dist_day_so_context

ADM = 'dist_van_sales.group_dist_admin'
SUP = 'dist_van_sales.group_dist_supervisor'

# Release gate (assignment 21): Business Day close is released after supervisor review of the tested candidate.
# No user, context or setting can change it.
DIST_BD_CLOSE_ENABLED = True


def dist_check_close_enabled():
    if not DIST_BD_CLOSE_ENABLED:
        raise UserError(_('Closing a Business Day is not enabled yet; it is released after review.'))


class DistBusinessDay(models.Model):
    _inherit = 'dist.business.day'

    sale_order_ids = fields.One2many('sale.order', 'dist_business_day_id', string='Day Sales Orders',            # M-12
                                     domain=[('dist_is_day_so', '=', True)], readonly=True)
    sale_order_count = fields.Integer(compute='_compute_sale_order_count', string='Day SOs')

    def _compute_sale_order_count(self):
        for bd in self:
            bd.sale_order_count = self.env['sale.order'].search_count([('dist_business_day_id', '=', bd.id),
                                                                       ('dist_is_day_so', '=', True)])

    def action_open_day_sos(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': _('Day Sales Orders'), 'res_model': 'sale.order',
                'view_mode': 'tree,form', 'domain': [('dist_business_day_id', '=', self.id), ('dist_is_day_so', '=', True)]}

    def action_open_payments(self):
        """FR-BD-06 "Payments": shown only to accounting readers (CSH, ACC, AUD; owner decision 2026-11-20). The
        visibility change of the smart button is recorded for review (E6-04)."""
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': _('Distribution Payments'), 'res_model': 'account.payment',
                'view_mode': 'tree,form', 'domain': [('dist_business_day_id', '=', self.id), ('dist_payment_kind', '!=', False)]}

    # ------------------------------------------------------------------ Create Day SO
    def action_create_day_so(self):
        self._dist_check_groups(SUP, ADM, message=_('Only a Supervisor or a Distribution Admin can create Day Sales Orders.'))
        self.ensure_one()
        self.check_access_rule('read')
        Day = self.env['dist.distributor.day']
        # BR-18: only Cleared days are posted; a Pending day (unexplained difference) is never included.
        candidates = Day.search([('business_day_id', '=', self.id), ('state', '=', 'cleared')], order='id')  # caller scope
        self._dist_lock_versioned()
        candidates._dist_lock_versioned()
        if self.state != 'open':                                                          # SM-02-T09 G2
            raise UserError(_('Create Day SO needs an open Business Day (%(bd)s is %(state)s).', bd=self.name,
                              state=dist_state_label(self)))
        days = candidates.filtered(lambda d: d.state == 'cleared' and not d.sale_order_id)  # G1, G3 (BR-14, BR-21)
        if not days:                                                                       # FR-SO-06, BR-14
            return self._dist_notify(_('Nothing to post.'))
        self.company_id._dist_check_settings(['dist_pricelist_id', 'dist_customer_id', 'dist_sales_tax_id'])  # FR-SET-04
        orders = self.env['sale.order']
        posted_without_sales = Day
        for warehouse in days.mapped('warehouse_id').sorted('id'):                         # BR-19
            wh_days = days.filtered(lambda d: d.warehouse_id == warehouse)
            invoices = self.env['dist.pre.invoice'].search([('distributor_day_id', 'in', wh_days.ids),
                                                            ('state', '!=', 'cancelled')])
            sold_days = invoices.mapped('distributor_day_id')
            zero = wh_days - sold_days
            if zero:                                                                       # SDD-02, FR-SO-05
                zero._dist_system().write({'state': 'posted'})
                posted_without_sales |= zero
            if sold_days:
                order = self._dist_create_day_so(warehouse, sold_days, invoices)
                sold_days._dist_system().write({'state': 'posted', 'sale_order_id': order.id})   # FR-SO-05
                orders |= order
        for day in days:
            day.message_post(body=_('Posted by Create Day SO%s.', (' (%s)' % day.sale_order_id.name) if day.sale_order_id else ''))
        if not orders:
            return self._dist_notify(_('%s distributor-days without sales were posted; no Day Sales Order was needed.',
                                       len(posted_without_sales)))
        return {'type': 'ir.actions.act_window', 'name': _('Day Sales Orders'), 'res_model': 'sale.order',
                'view_mode': 'tree,form', 'domain': [('id', 'in', orders.ids)]}

    def _dist_notify(self, message):
        return {'type': 'ir.actions.client', 'tag': 'display_notification',
                'params': {'message': message, 'type': 'info', 'sticky': False}}

    def _dist_day_so_expected_total(self, invoices):
        return sum(invoices.mapped('amount_total'))

    # FR-SO-03 / INT-ODOO-04: lines aggregate non-cancelled pre-invoice lines per product, base UoM and price, created
    # with explicit price, tax and route; INT-ODOO-10: invoicing and reconciliation stay standard (ACC).
    def _dist_create_day_so(self, warehouse, days, invoices):
        """FR-SO-02/03/04, SDD-07/08 for one warehouse, as the caller under the Create Day SO token."""
        company = self.company_id
        config = self.env['dist.warehouse.config'].search([('warehouse_id', '=', warehouse.id)], limit=1)
        if not config.is_initialized:                                                      # L-M11-OPERATIONAL
            raise UserError(_('The distribution configuration of %s is not ready; Initialize it first.', warehouse.display_name))
        lines = self.env['dist.pre.invoice.line'].search([('pre_invoice_id', 'in', invoices.ids)], order='product_id, id')
        currency = company.dist_pricelist_id.currency_id
        aggregated = OrderedDict()                                                         # SDD-08
        for line in lines:
            key = (line.product_id, currency.round(line.price_unit_base))
            aggregated[key] = aggregated.get(key, 0.0) + line.qty_base
        tax = company.dist_sales_tax_id
        order_lines = [(0, 0, {'product_id': product.id, 'product_uom_qty': qty, 'product_uom': product.uom_id.id,
                               'price_unit': price, 'tax_id': [(6, 0, tax.ids)], 'route_id': config.delivery_route_id.id})
                       for (product, price), qty in aggregated.items()
                       if not float_is_zero(qty, precision_rounding=product.uom_id.rounding)]
        order = self.env['sale.order'].with_context(**dist_day_so_context(self.env)).create({
            'partner_id': company.dist_customer_id.id, 'pricelist_id': company.dist_pricelist_id.id,
            'warehouse_id': warehouse.id, 'company_id': company.id, 'origin': '%s/%s' % (self.name, warehouse.code),
            'dist_business_day_id': self.id, 'dist_is_day_so': True, 'order_line': order_lines})
        expected = self._dist_day_so_expected_total(invoices)
        if currency.compare_amounts(order.amount_total, expected) != 0:                  # FR-SO-04 (ISSUE-28 open)
            raise UserError(_('The Day Sales Order of %(warehouse)s totals %(so)s but its pre-invoices total %(expected)s; '
                              'nothing was created.', warehouse=warehouse.display_name, so=order.amount_total,
                              expected=currency.round(expected)))
        return order

    # ------------------------------------------------------------------ Close (SM-01-T02)
    def action_close(self):
        """SM-01-T02 / FR-BD-04 / BR-01 / DEC-110, behind ``DIST_BD_CLOSE_ENABLED``."""
        self._dist_check_groups(SUP, ADM, message=_('Only a Supervisor or a Distribution Admin can close a Business Day.'))
        self.ensure_one()
        dist_check_close_enabled()
        self._dist_close_lock()                                                  # company → BD (L2)
        self.invalidate_recordset()
        if self.state != 'open':
            raise UserError(_('Only an open Business Day can be closed (%(bd)s is %(state)s).', bd=self.name,
                              state=dist_state_label(self)))
        details, hidden = self._dist_se07_close_facts()
        if details or hidden:
            if hidden:
                details.append(_('%s further blockers are in warehouses you cannot access.', hidden))
            raise UserError(_('The Business Day %(bd)s cannot be closed:\n%(blockers)s', bd=self.name,
                              blockers='\n'.join('- %s' % d for d in details)))
        self._dist_system().write({'state': 'closed', 'closed_by_id': self.env.uid, 'closed_on': fields.Datetime.now()})
        self.message_post(body=_('Business Day closed.'))
        return True

    def _dist_se07_close_facts(self):
        """SE-07 ``business_day.company_facts``, close path (DEC-107, DEC-110). The caller holds the company and
        BD locks and was checked as SUP/ADM with read access to this BD. Every blocker of this BD in every
        warehouse is found with an elevated read; a message is returned only for blockers the caller can read
        (searched again as the caller); the others count in one generic number. Nothing is written."""
        self.ensure_one()
        facts = self.sudo()  # SE-07 business_day.company_facts (DEC-107/DEC-110, SM-01-T02 close blockers)
        blockers = facts._dist_close_blockers()
        details, hidden = [], 0
        for record, message in blockers:
            try:
                readable = bool(self.env[record._name].search_count([('id', '=', record.id)]))
            except AccessError:
                readable = False
            if readable:
                details.append(message)
            else:
                hidden += 1
        return details, hidden

    def _dist_close_blockers(self):
        """[(record, message)] for G1…G4 of SM-01-T02, read in this record's environment."""
        return (self._dist_close_blockers_days() + self._dist_close_blockers_transfers()
                + self._dist_close_blockers_orders() + self._dist_close_blockers_collections())

    def _dist_close_days(self):
        return self.env['dist.distributor.day'].search([('business_day_id', '=', self.id)], order='id')

    def _dist_close_blockers_days(self):                                                       # G1 / BR-02 (Pending blocks)
        return [(day, _('Distributor-day %(day)s is %(state)s, not posted.', day=day.name,
                        state=dict(day._fields['state']._description_selection(self.env)).get(day.state)))
                for day in self._dist_close_days() if day.state != 'posted']

    def _dist_close_blockers_transfers(self):                                                  # G2
        pickings = self.env['stock.picking'].search([('dist_distributor_day_id', 'in', self._dist_close_days().ids),
                                                     ('dist_transfer_kind', 'in', ('sold', 'sold_reverse'))], order='id')
        result = []
        for picking in pickings:
            done_needed = picking.dist_transfer_kind == 'sold'
            if done_needed and picking.state == 'cancel' and not picking.dist_distributor_day_id._dist_sold_quantities():
                # DEC-111 (D-10, Q-S6-08): a sold transfer the module cancelled because its day has no remaining
                # sale demand (W-04 cancelled every sale, SM-03-T05) does not block; a sold transfer with
                # outstanding demand still must be done
                continue
            if picking.state != 'done' and (done_needed or picking.state != 'cancel'):
                result.append((picking, _('Van transfer %(picking)s is %(state)s; it must be done.', picking=picking.name,
                                          state=picking.state)))
        return result

    def _dist_close_blockers_orders(self):                                                     # G3 (DEC-106)
        orders = self.env['sale.order'].search([('dist_business_day_id', '=', self.id), ('dist_is_day_so', '=', True),
                                                ('state', '!=', 'cancel')], order='id')
        result = []
        for order in orders:
            if order.state != 'sale':
                result.append((order, _('Day Sales Order %s is not confirmed.', order.name)))
            for picking in order.picking_ids.filtered(lambda p: p.state not in ('done', 'cancel')):
                result.append((picking, _('Delivery %(picking)s of %(order)s is not done.', picking=picking.name,
                                          order=order.name)))
        return result

    def _dist_close_blockers_collections(self):                                                # G4 (DEC-110)
        collections = self.env['dist.collection'].search([('business_day_id', '=', self.id), ('state', '=', 'synced')],
                                                         order='id')
        return [(col, _('Collection %(collection)s of %(distributor)s (%(amount)s) is not registered; a Cashier registers '
                        'it with Register later collections.', collection=col.name,
                        distributor=col.distributor_id.display_name, amount=col.amount)) for col in collections]


class DistDistributorDayDaySo(models.Model):
    _inherit = 'dist.distributor.day'

    _dist_protected_fields = DistDistributorDay._dist_protected_fields + ('sale_order_id',)

    sale_order_id = fields.Many2one('sale.order', string='Day Sales Order', readonly=True, index=True, copy=False,  # M-13
                                    ondelete='restrict')

    def action_open_day_so(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': 'sale.order', 'view_mode': 'form', 'res_id': self.sale_order_id.id}


class DistPreInvoiceDaySo(models.Model):
    _inherit = 'dist.pre.invoice'

    sale_order_id = fields.Many2one(related='distributor_day_id.sale_order_id', store=True, index=True,             # M-15
                                    string='Day Sales Order')


class DistCollectionDaySo(models.Model):
    _inherit = 'dist.collection'

    original_sale_order_id = fields.Many2one(related='pre_invoice_id.sale_order_id', string='Original Day SO')     # M-17


class AccountPaymentDaySo(models.Model):
    _inherit = 'account.payment'

    dist_original_sale_order_ids = fields.Many2many('sale.order', string='Original Day SOs',                       # X-22
                                                    compute='_compute_dist_original_sale_order_ids')

    @api.depends('state', 'dist_payment_kind', 'dist_collection_ids', 'dist_collection_ids.payment_id',
                 'dist_collection_ids.pre_invoice_id.sale_order_id')
    def _compute_dist_original_sale_order_ids(self):
        """X-22 / FR-COL-05, as the caller (the payment form is shown only to accounting readers): posted →
        the Day SOs of the collections linked by M-17; otherwise those of the draft selection."""
        Collection = self.env['dist.collection']
        for pay in self:
            if pay.dist_payment_kind != 'later_collection' or not pay.id:
                pay.dist_original_sale_order_ids = False
                continue
            collections = Collection.search([('payment_id', '=', pay.id)]) if pay.state == 'posted' else pay.dist_collection_ids
            pay.dist_original_sale_order_ids = collections.mapped('pre_invoice_id.sale_order_id')
