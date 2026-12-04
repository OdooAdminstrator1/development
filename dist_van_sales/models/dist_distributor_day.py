from collections import defaultdict

import logging

from odoo import _, api, fields, models
from odoo.tools import float_compare, float_is_zero
from odoo.exceptions import AccessError, UserError

from .dist_business_day import BD_SETTINGS
from .dist_common import _SYSTEM_TOKEN, dist_state_label

ADM = 'dist_van_sales.group_dist_admin'
SUP = 'dist_van_sales.group_dist_supervisor'
WHK = 'dist_van_sales.group_dist_keeper'
CSH = 'dist_van_sales.group_dist_cashier'
ACC = 'dist_van_sales.group_dist_accountant'

_logger = logging.getLogger(__name__)


def dist_derive_state(state, stock_done, cash_confirmed, amount_unexplained, approval_valid, currency):
    """SDD-04 state derivation (L-SM02-R1…R3), a pure function of stored facts. Open and Posted are
    never produced or changed by it."""
    if state not in ('closing', 'pending', 'cleared'):
        return state
    gap = not currency.is_zero(amount_unexplained)
    if cash_confirmed and gap and not approval_valid:                       # rule 1
        return 'pending'
    cash_ok = cash_confirmed and (not gap or approval_valid)
    if stock_done and cash_ok:                                              # rule 2
        return 'cleared'
    return 'closing'                                                        # rule 3


class DistDistributorDay(models.Model):
    """M-13 Distributor-day (SM-02-T01/T11, FR-DDY-01/02/03, FR-BD-05, SDD-02).

    Available in this version: creation (top-up, manual), opening snapshot, Discard. Not yet:
    Start closing / Stock done / Reopen (they create the `sold` transfer from pre-invoices of Step 4
    and need the Step-3 count path, Q-S3-07/08) and every cash field (Step 5).
    """
    _name = 'dist.distributor.day'
    _inherit = ['mail.thread', 'mail.activity.mixin', 'dist.protected.mixin']
    _description = 'Distributor-day'
    _order = 'business_day_id desc, distributor_id'
    _dist_protected_fields = ('name', 'business_day_id', 'distributor_id', 'vehicle_id', 'warehouse_id',
                              'vehicle_location_id', 'state', 'stock_done', 'stock_done_by_id', 'stock_done_on', 'closing_started_on', 'closing_started_by_id', 'currency_id', 'company_id', 'dist_lock_seq',
                              'cash_reason_id', 'cash_reason_note', 'cash_approved_amount', 'cash_approved_by_id',
                              'cash_approved_on')

    name = fields.Char(compute='_compute_name', store=True, readonly=True)
    business_day_id = fields.Many2one('dist.business.day', required=True, readonly=True, ondelete='restrict', index=True)
    distributor_id = fields.Many2one('dist.distributor', required=True, readonly=True, index=True)
    vehicle_id = fields.Many2one('dist.vehicle', required=True, readonly=True, index=True)
    warehouse_id = fields.Many2one('stock.warehouse', required=True, readonly=True, index=True)
    vehicle_location_id = fields.Many2one('stock.location', required=True, readonly=True)
    state = fields.Selection([('open', 'Open'), ('closing', 'Closing'), ('pending', 'Pending'),
                              ('cleared', 'Cleared'), ('posted', 'Posted')], required=True, default='open',
                             readonly=True, tracking=True, index=True)
    stock_done = fields.Boolean(readonly=True, tracking=True)
    stock_done_by_id = fields.Many2one('res.users', string='Stock done by', readonly=True)
    stock_done_on = fields.Datetime(string='Stock done on', readonly=True)
    closing_started_on = fields.Datetime(readonly=True)
    closing_started_by_id = fields.Many2one('res.users', readonly=True)
    pre_invoice_ids = fields.One2many('dist.pre.invoice', 'distributor_day_id', string='Pre-invoices', readonly=True)
    collection_ids = fields.One2many('dist.collection', 'distributor_day_id', string='Collections', readonly=True)
    picking_ids = fields.One2many('stock.picking', 'dist_distributor_day_id', string='Transfers')
    scrap_ids = fields.One2many('stock.scrap', 'dist_distributor_day_id', string='Scraps')
    sold_transfer_ids = fields.Many2many('stock.picking', string='Sold transfers', compute='_compute_sold_transfer_ids')  # M-13
    line_ids = fields.One2many('dist.distributor.day.line', 'distributor_day_id', string='Stock snapshot', readonly=True)
    currency_id = fields.Many2one('res.currency', required=True, readonly=True)
    company_id = fields.Many2one('res.company', required=True, readonly=True, index=True)
    dist_lock_seq = fields.Integer(string='Lock revision', readonly=True, copy=False, default=0)

    # M-13 cash part (Step 5, FR-CSH-04, BR-27/28/29). Stored derived values only (Q-S5-09).
    dist_payment_ids = fields.One2many('account.payment', 'dist_distributor_day_id', string='Distribution payments',
                                       readonly=True)
    amount_expected = fields.Monetary(compute='_compute_cash', store=True, string='Expected')
    amount_paid_at_sale = fields.Monetary(compute='_compute_cash', store=True, string='Paid at sale')
    amount_retailer_credit = fields.Monetary(compute='_compute_cash', store=True, string='Retailer credit')
    handover_payment_id = fields.Many2one('account.payment', compute='_compute_cash', store=True, string='Cash handover')
    amount_handed = fields.Monetary(compute='_compute_cash', store=True, string='Handed over')
    cash_confirmed = fields.Boolean(compute='_compute_cash', store=True)
    amount_unexplained = fields.Monetary(compute='_compute_cash', store=True, string='Unexplained difference')
    cash_reason_id = fields.Many2one('dist.cash.reason', string='Cash difference reason', readonly=True, tracking=True)
    cash_reason_note = fields.Text(string='Cash difference note', readonly=True)
    cash_approved_amount = fields.Monetary(string='Approved difference', readonly=True, tracking=True)
    cash_approved_by_id = fields.Many2one('res.users', string='Approved by', readonly=True)
    cash_approved_on = fields.Datetime(string='Approved on', readonly=True)
    cash_ok = fields.Boolean(compute='_compute_cash_ok', string='Cash OK')

    _sql_constraints = [('distributor_bd_uniq', 'unique(distributor_id, business_day_id)',
                         'A distributor-day already exists for this distributor and Business Day.')]

    @api.depends('state', 'pre_invoice_ids.state', 'pre_invoice_ids.amount_total', 'pre_invoice_ids.amount_paid_at_sale',
                 'dist_payment_ids.state', 'dist_payment_ids.amount', 'dist_payment_ids.dist_payment_kind')
    def _compute_cash(self):
        for day in self:
            invoices = day.pre_invoice_ids.filtered(lambda i: i.state != 'cancelled')
            expected = sum(invoices.mapped('amount_total'))                                   # BR-27
            paid = sum(invoices.mapped('amount_paid_at_sale'))
            handover = day.dist_payment_ids.filtered(lambda p: p.dist_payment_kind == 'day_handover'
                                                     and p.state == 'posted')[:1]
            day.amount_expected = expected
            day.amount_paid_at_sale = paid
            day.amount_retailer_credit = expected - paid                                      # BR-28
            day.handover_payment_id = handover
            day.amount_handed = handover.amount if handover else 0.0
            # "no handover payment" read as "no posted one" (F-S5-06); collections never count (BR-29)
            day.cash_confirmed = bool(handover) or (day.currency_id.is_zero(paid) and day.state != 'open')
            day.amount_unexplained = paid - day.amount_handed

    def _dist_approval_valid(self):
        """FR-CSH-07 / Q-S5-10: an approval is valid only while the difference equals the approved amount."""
        self.ensure_one()
        return bool(self.cash_approved_on) and self.currency_id.compare_amounts(
            self.cash_approved_amount, self.amount_unexplained) == 0

    @api.depends('cash_confirmed', 'amount_unexplained', 'cash_approved_amount', 'cash_approved_on')
    def _compute_cash_ok(self):
        for day in self:
            day.cash_ok = day.cash_confirmed and (day.currency_id.is_zero(day.amount_unexplained) or day._dist_approval_valid())

    def _dist_derived_state(self):
        self.ensure_one()
        return dist_derive_state(self.state, self.stock_done, self.cash_confirmed, self.amount_unexplained,
                                 self._dist_approval_valid(), self.currency_id)

    # SM-02-T03 (closing -> pending, rule 1), SM-02-T05 (pending -> closing, rule 3), SM-02-T06 (pending -> cleared,
    # rule 2) and SM-02-T07 (cleared -> pending, rule 1) are applied here by the system recompute.
    def _dist_recompute_state(self, event):
        """SDD-04 recompute (FR-DDY-09). The caller holds the day lock and has passed its own checks.
        Writes the state only when it changes, then the transition effects (FR-CSH-05): entering
        Pending schedules the cash-difference activity, leaving Pending closes it."""
        for day in self:
            day.invalidate_recordset(['cash_confirmed', 'amount_unexplained'])
            old, new = day.state, day._dist_derived_state()
            if new == old:
                continue
            day._dist_system().write({'state': new})
            if new == 'pending':
                day._dist_schedule_cash_activity()
            elif old == 'pending':
                day._dist_close_cash_activity(event)

    def _dist_cash_activity_type(self):
        return self.env.ref('dist_van_sales.mail_act_dist_cash_difference')

    def _dist_cash_activity_users(self):
        """Q-S5-08 default: active internal users holding SUP (directly or through ADM) whose allowed
        warehouses contain the day's warehouse, in the day's company."""
        group = self.env.ref(SUP)
        return group.users.filtered(lambda u: u.active and not u.share and self.company_id in u.company_ids
                                    and self.warehouse_id in u.dist_allowed_warehouse_ids)

    def _dist_schedule_cash_activity(self):
        self.ensure_one()
        atype = self._dist_cash_activity_type()
        amount = '%s %s' % (self.currency_id.round(self.amount_unexplained), self.currency_id.name)
        for user in self._dist_cash_activity_users():
            self.activity_schedule(activity_type_id=atype.id, user_id=user.id, date_deadline=fields.Date.context_today(self),
                                   summary=_('Cash difference to review: %s', amount),
                                   note=_('Distributor-day %(day)s has an unexplained cash difference of %(amount)s.',
                                          day=self.name, amount=amount))

    def _dist_close_cash_activity(self, event):
        self.ensure_one()
        activities = self.activity_ids.filtered(lambda a: a.activity_type_id == self._dist_cash_activity_type())
        if activities:
            activities.action_feedback(feedback=_('Closed: %s.', event))

    @api.model
    def _dist_upgrade_recompute(self):
        """Q-S5-11: called by the module data on install/upgrade (superuser of the update). Re-derives the
        state of Closing/Pending/Cleared days from stored facts only; no payment, accounting or activity
        effect is applied. Changes are logged."""
        for day in self.search([('state', 'in', ('closing', 'pending', 'cleared'))]):
            new = day._dist_derived_state()
            if new != day.state:
                _logger.info('dist_van_sales upgrade: distributor-day %s %s -> %s (stock done %s, cash confirmed %s)',
                             day.name, day.state, new, day.stock_done, day.cash_confirmed)
                day.write({'state': new})
        return True

    @api.depends('picking_ids.dist_transfer_kind')
    def _compute_sold_transfer_ids(self):
        """M-13: the day's ``sold`` and ``sold_reverse`` transfers (DEC-095, SDD-11)."""
        for day in self:
            day.sold_transfer_ids = day.picking_ids.filtered(lambda p: p.dist_transfer_kind in ('sold', 'sold_reverse'))

    @api.depends('business_day_id.name', 'distributor_id.code')
    def _compute_name(self):
        for day in self:
            day.name = '%s/%s' % (day.business_day_id.name or '', day.distributor_id.code or '')

    # ------------------------------------------------------------------ creation (SM-02-T01)
    @api.model
    def _dist_ensure(self, distributor, business_day, manual=False):
        """SM-02-T01 / FR-DDY-01/02 / SDD-02, as the caller. Locks BD → vehicle (versioned), re-checks
        the guards under the lock, snapshots vehicle, warehouse, location and currency, and stores the
        opening quantities. Returns the existing day for top-ups (G3)."""
        distributor.ensure_one()
        business_day.ensure_one()
        self.check_access_rights('create')
        business_day.check_access_rule('read')
        distributor.check_access_rule('read')
        vehicle = distributor.vehicle_id
        if not vehicle:
            raise UserError(_('The distributor %s has no vehicle.', distributor.display_name))
        vehicle.check_access_rule('read')
        business_day._dist_lock_versioned()
        vehicle._dist_lock_van()
        if business_day.state != 'open':                                     # G1
            raise UserError(_('The Business Day %(bd)s is %(state)s, not open; no distributor-day can start.',
                              bd=business_day.name, state=dist_state_label(business_day)))
        if not distributor.active or distributor.account_state == 'deactivated' or distributor.vehicle_id != vehicle:  # G2
            raise UserError(_('The distributor %s is not active or has no vehicle.', distributor.display_name))
        if business_day.company_id != distributor.company_id:
            raise UserError(_('The distributor %(distributor)s and the Business Day %(bd)s belong to different companies.',
                              distributor=distributor.display_name, bd=business_day.name))
        existing = self.search([('distributor_id', '=', distributor.id), ('business_day_id', '=', business_day.id)])
        if existing:                                                          # G3
            if manual:
                raise UserError(_('A distributor-day already exists: %s', existing.name))
            return existing
        company = business_day.company_id
        company._dist_check_settings(['dist_pricelist_id'])
        quantities = vehicle._dist_van_quantities()
        # FR-DDY-02 opening = available-for-sale. The "minus unsent sales" term (Step 4) is zero while
        # no pre-invoice model exists (Q-S3-08: explicit PARTIAL, see requirements_status).
        day = self._dist_system().create({
            'business_day_id': business_day.id, 'distributor_id': distributor.id, 'vehicle_id': vehicle.id,
            'warehouse_id': vehicle.home_warehouse_id.id, 'vehicle_location_id': vehicle.location_id.id,
            'currency_id': company.dist_pricelist_id.currency_id.id, 'company_id': company.id,
            'line_ids': [(0, 0, {'product_id': p.id, 'opening_qty': q}) for p, q in quantities.items()],
        })
        day.check_access_rule('create')  # RR-04a on the snapshot warehouse
        payments = self.env['account.payment'].search([('dist_distributor_id', '=', distributor.id),
                                                       ('dist_business_day_id', '=', business_day.id)])
        if payments:   # X-19 of draft payments entered before the day existed
            self.env.add_to_compute(payments._fields['dist_distributor_day_id'], payments)
        return day

    @api.model_create_multi
    def create(self, vals_list):
        """Manual creation (FR-DDY-01) accepts only business_day_id and distributor_id and goes
        through _dist_ensure; everything else is server-built."""
        if self._dist_is_system():
            return super().create(vals_list)
        days = self.browse()
        for vals in vals_list:
            extra = set(k for k, v in vals.items() if v) - {'business_day_id', 'distributor_id'}
            if extra:
                raise UserError(_('These fields are set by the system only: %s', self._dist_field_label(sorted(extra))))
            self._dist_check_groups(WHK, SUP, ADM, message=_('Only a Warehouse Keeper, Supervisor or Distribution Admin '
                                                             'can create a distributor-day.'))
            days |= self._dist_ensure(self.env['dist.distributor'].browse(vals.get('distributor_id')),
                                      self.env['dist.business.day'].browse(vals.get('business_day_id')), manual=True)
        return days

    def write(self, vals):
        self._dist_check_protected_write(vals)
        closed = self.filtered(lambda d: d.business_day_id.state == 'closed')
        if not self._dist_is_system() and closed and set(vals) - {'message_follower_ids', 'activity_ids'}:
            raise UserError(_('The distributor-day %(day)s belongs to the closed Business Day %(bd)s and is read-only.',
                              day=closed[0].name, bd=closed[0].business_day_id.name))  # FR-BD-05
        return super().write(vals)

    def unlink(self):
        if not self._dist_is_system():
            raise UserError(_('Use "Discard" to remove an empty distributor-day.'))
        return super().unlink()

    def action_discard(self):
        """SM-02-T11 / FR-DDY-03: SUP/ADM discard an empty Open distributor-day (no transfers, no
        scraps; pre-invoices, collections and sync logs do not exist before Steps 4/7)."""
        self._dist_check_groups(SUP, ADM, message=_('Only a Supervisor or a Distribution Admin can discard a distributor-day.'))
        self.check_access_rights('unlink')
        self.check_access_rule('unlink')
        self._dist_lock_versioned()
        for day in self:
            if day.state != 'open':
                raise UserError(_('Only an Open distributor-day can be discarded (%(day)s is %(state)s).', day=day.name,
                                  state=dist_state_label(day)))
            pickings = self.env['stock.picking'].with_context(active_test=False).search_count([('dist_distributor_day_id', '=', day.id)])
            scraps = self.env['stock.scrap'].search_count([('dist_distributor_day_id', '=', day.id)])
            if pickings or scraps:
                raise UserError(_('The distributor-day %s has transfers or scraps and cannot be discarded.', day.name))
        self._dist_system().unlink()
        return {'type': 'ir.actions.act_window_close'}

    def action_topup(self):
        """FR-LD-01: open W-01 for this Open day (WHK/ADM)."""
        self.ensure_one()
        return self.vehicle_id.with_context(default_business_day_id=self.business_day_id.id).action_topup()

    # ------------------------------------------------------------------ Start closing (SM-02-T02)
    def action_start_closing(self):
        """SM-02-T02 / FR-DDY-04/06 (WHK, SUP, ADM). Locks vehicle → day; G1 BD open; G2 no load
        transfer of this day still open; then state Closing (the sync services refuse new items,
        BR-11) and one ``sold`` transfer van → Delivery with Σ base quantities of the non-cancelled
        pre-invoices per product (none when the total is zero), confirmed."""
        self._dist_check_groups(WHK, SUP, ADM, message=_('Only a Warehouse Keeper, Supervisor or Distribution Admin can '
                                                          'start closing a distributor-day.'))
        self.ensure_one()
        self.check_access_rule('write')
        if self.env.context.get('dist_ask_start_closing'):
            # FR-DDY-05: the form button first shows the app's last sync time and last reported unsynced count
            return {'type': 'ir.actions.act_window', 'res_model': 'dist.start.closing.wizard', 'view_mode': 'form',
                    'target': 'new', 'name': _('Start closing'), 'context': {'default_day_id': self.id}}
        self.company_id._dist_check_settings(BD_SETTINGS)                              # FR-SET-04
        self.vehicle_id._dist_lock_van()
        self._dist_lock_versioned()
        if self.state != 'open':
            raise UserError(_('Start closing needs an Open distributor-day (%(day)s is %(state)s).', day=self.name,
                              state=dist_state_label(self)))
        if self.business_day_id.state != 'open':                                     # G1
            raise UserError(_('Start closing needs an open Business Day (%(bd)s of %(day)s is %(state)s).',
                              bd=self.business_day_id.name, day=self.name, state=dist_state_label(self.business_day_id)))
        loads = self.env['stock.picking'].search([('dist_distributor_day_id', '=', self.id), ('dist_transfer_kind', '=', 'load'),
                                                  ('state', 'not in', ('done', 'cancel'))])
        if loads:                                                                     # G2
            raise UserError(_('Validate or cancel the load transfers first: %s.', ', '.join(loads.mapped('name'))))
        self._dist_system().write({'state': 'closing', 'closing_started_on': fields.Datetime.now(),
                                   'closing_started_by_id': self.env.uid})
        totals = self._dist_sold_quantities()
        if totals:
            self._dist_create_transfer('sold', self.vehicle_location_id, self._dist_delivery_location(), totals,
                                       confirm=True)
        self._dist_recompute_state(_('closing started'))      # SM-02-T02 "recompute" (always Closing)
        return True

    def _dist_sold_quantities(self):
        totals = defaultdict(float)
        lines = self.env['dist.pre.invoice.line'].search([('pre_invoice_id.distributor_day_id', '=', self.id),
                                                          ('pre_invoice_id.state', '!=', 'cancelled')])
        for line in lines:
            totals[line.product_id] += line.qty_base
        return {p: q for p, q in totals.items() if not float_is_zero(q, precision_rounding=p.uom_id.rounding)}

    # FR-DDY-06: the one sold transfer (van -> Delivery location) created by Start closing.
    def _dist_sold_picking(self):
        return self.env['stock.picking'].search([('dist_distributor_day_id', '=', self.id), ('dist_transfer_kind', '=', 'sold'),
                                                 ('state', '!=', 'cancel')], limit=1)

    def _dist_delivery_location(self):
        config = self.env['dist.warehouse.config'].with_context(active_test=False).search(
            [('warehouse_id', '=', self.warehouse_id.id)], limit=1)
        if not config.delivery_location_id:
            raise UserError(_('The warehouse %s has no Delivery location.', self.warehouse_id.display_name))
        return config.delivery_location_id

    def _dist_create_transfer(self, kind, source, dest, quantities, confirm, origin=None):
        picking = self.env['stock.picking'].with_context(self._dist_system().env.context).create({
            'picking_type_id': self.warehouse_id.int_type_id.id, 'location_id': source.id, 'location_dest_id': dest.id,
            'dist_transfer_kind': kind, 'dist_distributor_day_id': self.id, 'dist_business_day_id': self.business_day_id.id,
            'origin': origin or self.name, 'company_id': self.company_id.id,
            'move_ids': [(0, 0, {'name': product.display_name, 'product_id': product.id, 'product_uom_qty': qty,
                                 'product_uom': product.uom_id.id, 'location_id': source.id, 'location_dest_id': dest.id,
                                 'company_id': self.company_id.id}) for product, qty in quantities.items()]})
        if confirm:
            picking.action_confirm()
        return picking.with_env(self.env)   # the system marker never leaves this method

    def _dist_reduce_sold(self, quantities):
        """SM-03-T05, ``sold`` not done: reduce demand, cancel zero moves, cancel the transfer when empty.
        The authorized W-04 update of a protected sold transfer runs under the server-only marker."""
        sold = self._dist_sold_picking().with_context(dist_system_write=_SYSTEM_TOKEN)
        for product, qty in quantities.items():
            for move in sold.move_ids.filtered(lambda m: m.product_id == product and m.state != 'cancel'):
                remaining = move.product_uom_qty - qty
                if float_compare(remaining, 0.0, precision_rounding=product.uom_id.rounding) <= 0:
                    move._action_cancel()
                else:
                    move.write({'product_uom_qty': remaining})
        if all(m.state == 'cancel' for m in sold.move_ids):
            sold.action_cancel()

    def _dist_create_sold_reverse(self, quantities, pre_invoice):
        """SM-03-T05, ``sold`` done: one draft ``sold_reverse`` (Delivery → van) per cancellation (draft rule)."""
        return self._dist_create_transfer('sold_reverse', self._dist_delivery_location(), self.vehicle_location_id,
                                          quantities, confirm=False, origin=pre_invoice.name)

    def _dist_reset_stock_done(self):
        """SM-02-A2 effect (also the SDD-11 system reset)."""
        self.line_ids.with_context(dist_system_write=_SYSTEM_TOKEN).write({'kept_qty': 0.0})
        self._dist_system().write({'stock_done': False, 'stock_done_by_id': False, 'stock_done_on': False})

    def action_reopen_stock(self):
        """SM-02-A2 / FR-DDY-08 (WHK/ADM): G1 Closing/Pending/Cleared; refused when stock is not done."""
        self._dist_check_groups(WHK, ADM, message=_('Only a Warehouse Keeper or a Distribution Admin can reopen stock.'))
        self.ensure_one()
        self.check_access_rule('write')
        self.vehicle_id._dist_lock_van()
        self._dist_lock_versioned()
        if self.state not in ('closing', 'pending', 'cleared'):
            raise UserError(_('Stock can be reopened only on a Closing, Pending or Cleared distributor-day (%(day)s is '
                              '%(state)s).', day=self.name, state=dist_state_label(self)))
        if not self.stock_done:
            raise UserError(_('Stock cannot be reopened: Stock done is not set for %s.', self.name))
        self._dist_reset_stock_done()
        self._dist_recompute_state(_('stock reopened'))       # SM-02-T08
        return True

    # ------------------------------------------------------------------ cash (Step 5, FR-CSH-01/06, FR-COL-03)
    def _dist_check_cash_button(self):
        self._dist_check_groups(CSH, ACC, message=_('Only a Cashier or an Accountant can register distribution payments.'))
        self.ensure_one()
        self.check_access_rule('read')

    def _dist_payment_defaults(self, kind):
        company = self.company_id
        context = {'default_payment_type': 'inbound', 'default_partner_type': 'customer',
                   'default_partner_id': company.dist_customer_id.id, 'default_dist_payment_kind': kind,
                   'default_dist_distributor_id': self.distributor_id.id,
                   'default_dist_business_day_id': self.business_day_id.id, 'default_currency_id': self.currency_id.id}
        if company.dist_cash_journal_id:
            context['default_journal_id'] = company.dist_cash_journal_id.id
        return context

    def action_register_handover(self):
        """FR-CSH-01 (CSH, ACC): a new, unsaved payment form; it writes nothing."""
        self._dist_check_cash_button()
        if self.state not in ('closing', 'pending'):
            raise UserError(_('A cash handover is registered for a Closing or Pending distributor-day (%(day)s is '
                              '%(state)s).', day=self.name, state=dist_state_label(self)))
        if self.handover_payment_id:
            raise UserError(_('The distributor-day %(day)s already has a posted cash handover: %(payment)s.',
                              day=self.name, payment=self.handover_payment_id.name))
        return {'type': 'ir.actions.act_window', 'res_model': 'account.payment', 'view_mode': 'form', 'target': 'current',
                'name': _('Cash handover'), 'context': self._dist_payment_defaults('day_handover')}

    def _dist_day_list(self, name, model, domain):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': name, 'res_model': model, 'view_mode': 'tree,form', 'domain': domain}

    def action_open_day_pickings(self):
        """L-VIEW-05 smart buttons (records the caller can read)."""
        return self._dist_day_list(_('Pickings'), 'stock.picking', [('dist_distributor_day_id', '=', self.id)])

    def action_open_day_pre_invoices(self):
        return self._dist_day_list(_('Pre-invoices'), 'dist.pre.invoice', [('distributor_day_id', '=', self.id)])

    def action_open_day_collections(self):
        return self._dist_day_list(_('Collections'), 'dist.collection', [('distributor_day_id', '=', self.id)])

    def action_open_day_sale_order(self):
        """L-VIEW-05 Day SO smart button: the Day Sales Order that holds this day's sales (FR-SO-02), as the caller."""
        self.ensure_one()
        if not self.sale_order_id:
            raise UserError(_('%s has no Day Sales Order yet.', self.name))
        return {'type': 'ir.actions.act_window', 'name': _('Day Sales Order'), 'res_model': 'sale.order',
                'view_mode': 'form', 'res_id': self.sale_order_id.id}

    def action_open_day_sync_log(self):
        """L-VIEW-05 Sync log smart button (FR-MON-04): API transactions of this distributor for this Business Day; the
        button is rendered for the sync-log readers only (SUP, WHK, AUD; ADM through SUP)."""
        return self._dist_day_list(_('Sync Log'), 'dist.sync.log', [('distributor_id', '=', self.distributor_id.id),
                                                                    ('business_day_id', '=', self.business_day_id.id)])

    def action_open_day_payments(self):
        """Payments: accounting readers only (owner decision 2026-11-20); the button is not rendered for others."""
        return self._dist_day_list(_('Distribution Payments'), 'account.payment', [('dist_distributor_day_id', '=', self.id)])

    def action_register_collections(self):
        """FR-COL-03 (CSH, ACC): a new payment prefilled with this day's synced collections and their total.
        The selection is a draft relation (X-21); nothing is registered before posting."""
        self._dist_check_cash_button()
        if self.state == 'open':
            raise UserError(_('Later collections of %s can be registered after closing has started.', self.name))
        if self.business_day_id.state == 'closed':                                   # DEC-110
            raise UserError(_('The Business Day %s is closed; use a correction document.', self.business_day_id.name))
        collections = self.env['dist.collection'].search([('distributor_day_id', '=', self.id), ('state', '=', 'synced')])
        if not collections:
            raise UserError(_('No synced collections to register on %s.', self.name))
        context = dict(self._dist_payment_defaults('later_collection'),
                       default_dist_collection_ids=[(6, 0, collections.ids)],
                       default_amount=self.currency_id.round(sum(collections.mapped('amount'))))
        return {'type': 'ir.actions.act_window', 'res_model': 'account.payment', 'view_mode': 'form', 'target': 'current',
                'name': _('Later collections'), 'context': context}

    def action_approve_cash(self):
        """L-ACT-12: open W-03 for a Pending day (SUP, ADM)."""
        self._dist_check_groups(SUP, ADM, message=_('Only a Supervisor or a Distribution Admin can approve a cash difference.'))
        self.ensure_one()
        self.check_access_rule('write')
        if self.state != 'pending':
            raise UserError(_('A cash difference can be approved only for a Pending distributor-day (%(day)s is %(state)s).',
                              day=self.name, state=self.state))
        return {'type': 'ir.actions.act_window', 'res_model': 'dist.cash.approve.wizard', 'view_mode': 'form',
                'target': 'new', 'name': _('Approve cash difference'), 'context': {'default_distributor_day_id': self.id}}

    def _dist_approve_cash(self, reason, note):
        """W-03 / SM-02-A3 / FR-CSH-06 as the caller (SUP/ADM hold write on the day; no elevation)."""
        self._dist_check_groups(SUP, ADM, message=_('Only a Supervisor or a Distribution Admin can approve a cash difference.'))
        self.ensure_one()
        self.check_access_rule('write')
        self._dist_lock_versioned()
        if self.state != 'pending':
            raise UserError(_('A cash difference can be approved only for a Pending distributor-day (%(day)s is %(state)s).',
                              day=self.name, state=self.state))
        if not reason or not reason.active or reason.company_id not in (self.company_id, self.env['res.company']):
            raise UserError(_('Choose an active cash-difference reason.'))
        if reason.is_system:
            raise UserError(_('The reason "%s" is applied automatically and cannot be chosen.', reason.name))
        self._dist_system().write({'cash_reason_id': reason.id, 'cash_reason_note': note,
                                   'cash_approved_amount': self.amount_unexplained, 'cash_approved_by_id': self.env.uid,
                                   'cash_approved_on': fields.Datetime.now()})
        self._dist_recompute_state(_('cash difference approved'))
        return True

    # ------------------------------------------------------------------ return / damaged (FR-STK-03/05)
    def _dist_check_stock_action(self, message):
        self.ensure_one()
        self.check_access_rule('write')
        if self.state == 'posted':                                          # FR-BD-05
            raise UserError('%s %s' % (message, _('The distributor-day is posted; use a correction document.')))
        if self.business_day_id.state == 'closed':
            raise UserError('%s %s' % (message, _('The Business Day %s is closed; use a correction document.',
                                                    self.business_day_id.name)))

    def _dist_check_closing_or_pending(self, action):
        """FR-DDY-11 as amended by DEC-108 (O-6): only in Closing or Pending (server side as well)."""
        if self.state not in ('closing', 'pending'):
            raise UserError(_('%(action)s is available only when the distributor-day is Closing or Pending (%(day)s is '
                              '%(state)s).', action=action, day=self.name, state=dist_state_label(self)))

    def action_return_to_wh(self):
        """FR-STK-03 (WHK/ADM): draft internal transfer van location → home stock prefilled with all
        current on-hand van quantities, kind `return`, linked to the day; the keeper reduces lines.
        Takes the van lock so the prefill is fresh."""
        self._dist_check_groups(WHK, ADM, message=_('Only a Warehouse Keeper or a Distribution Admin can return stock.'))
        self._dist_check_stock_action(_('No return is possible on distributor-day %s.', self.name))
        self._dist_check_closing_or_pending(_('Return to warehouse'))
        vehicle = self.vehicle_id
        vehicle._dist_lock_van()
        quantities = {p: q for p, q in vehicle._dist_van_quantities().items() if q > 0}
        if not quantities:
            raise UserError(_('Vehicle %s holds no stock to return.', vehicle.display_name))
        source, dest = self.vehicle_location_id, self.warehouse_id.lot_stock_id
        picking = self.env['stock.picking'].with_context(self._dist_system().env.context).create({
            'picking_type_id': self.warehouse_id.int_type_id.id, 'location_id': source.id, 'location_dest_id': dest.id,
            'dist_transfer_kind': 'return', 'dist_distributor_day_id': self.id, 'dist_business_day_id': self.business_day_id.id,
            'origin': self.name, 'company_id': self.company_id.id,
            'move_ids': [(0, 0, {'name': product.display_name, 'product_id': product.id, 'product_uom_qty': qty,
                                 'product_uom': product.uom_id.id, 'location_id': source.id, 'location_dest_id': dest.id,
                                 'company_id': self.company_id.id}) for product, qty in quantities.items()]})
        return {'type': 'ir.actions.act_window', 'res_model': 'stock.picking', 'res_id': picking.id, 'view_mode': 'form',
                'target': 'current'}

    def action_report_damaged(self):
        """FR-STK-05 (WHK/SUP/ADM): open a new standard scrap with source = vehicle location, linked to
        the day (the link is validated again on save, stock.scrap._dist_prepare_links)."""
        self._dist_check_groups(WHK, SUP, ADM, message=_('Only a Warehouse Keeper, Supervisor or Distribution Admin can '
                                                          'report damaged or lost stock.'))
        self._dist_check_stock_action(_('No damaged/lost report is possible on distributor-day %s.', self.name))
        self._dist_check_closing_or_pending(_('Report damaged/lost'))
        return {'type': 'ir.actions.act_window', 'res_model': 'stock.scrap', 'view_mode': 'form', 'target': 'current',
                'name': _('Report damaged/lost'),
                'context': {'default_location_id': self.vehicle_location_id.id, 'default_dist_distributor_day_id': self.id,
                            'default_company_id': self.company_id.id}}

    def action_count_van(self):
        """§8.5 action_count_van (WHK/ADM): standard Physical Inventory on the day's vehicle."""
        self._dist_check_groups(WHK, ADM, message=_('Only a Warehouse Keeper or a Distribution Admin can count a van.'))
        self._dist_check_stock_action(_('No count is possible on distributor-day %s.', self.name))
        return self.vehicle_id.action_count_van()

    def action_apply_van_count(self):
        self._dist_check_groups(WHK, ADM, message=_('Only a Warehouse Keeper or a Distribution Admin can count a van.'))
        self._dist_check_stock_action(_('No count is possible on distributor-day %s.', self.name))
        return self.vehicle_id.action_apply_van_count(distributor_day=self)

    # ------------------------------------------------------------------ Stock done (SM-02-A1)
    def _dist_stock_done_blockers(self):
        """G1–G3 on fresh data; returns the G4 warning text ('' when nothing to confirm). FR-STK-02: counted stock is
        never compared with app sales, and no count difference blocks Stock done."""
        self.ensure_one()
        if self.state not in ('closing', 'pending'):                                     # G1
            raise UserError(_('Stock done needs the distributor-day %(day)s in Closing or Pending (it is %(state)s).',
                              day=self.name, state=dist_state_label(self)))
        Picking = self.env['stock.picking'].with_context(active_test=False)
        sold = Picking.search([('dist_distributor_day_id', '=', self.id), ('dist_transfer_kind', '=', 'sold'),
                               ('state', '!=', 'cancel')])        # a sold transfer emptied by W-04 is cancelled
        if sold.filtered(lambda p: p.state != 'done'):                                    # G2 / BR-34
            raise UserError(_('The sold transfer of %s must be validated first.', self.name))
        reverse = Picking.search([('dist_distributor_day_id', '=', self.id), ('dist_transfer_kind', '=', 'sold_reverse')])
        open_reverse = reverse.filtered(lambda p: p.state not in ('done', 'cancel'))
        if open_reverse:                                                                   # G3
            raise UserError(_('Every sold-reverse transfer of %(day)s must be done or cancelled: %(transfers)s.',
                              day=self.name, transfers=', '.join(open_reverse.mapped('name'))))
        tree = [('location_id', 'child_of', self.vehicle_location_id.id)]
        draft_scraps = self.env['stock.scrap'].search_count(tree + [('state', '=', 'draft')])
        draft_pickings = Picking.search_count(['|', ('location_id', 'child_of', self.vehicle_location_id.id),
                                               ('location_dest_id', 'child_of', self.vehicle_location_id.id),
                                               ('state', 'not in', ('done', 'cancel'))])
        if draft_scraps or draft_pickings:                                                # G4
            return _('The vehicle location has %(scraps)s draft scrap(s) and %(pickings)s transfer(s) not done. '
                     'Kept quantities are taken from the current on-hand stock.', scraps=draft_scraps, pickings=draft_pickings)
        return ''

    def action_stock_done(self):
        """SM-02-A1 / FR-DDY-07 (WHK/ADM). Without G4 warnings it applies at once; otherwise it opens the
        confirmation wizard, which re-evaluates everything on confirm. No inventory adjustment."""
        self._dist_check_groups(WHK, ADM, message=_('Only a Warehouse Keeper or a Distribution Admin can set Stock done.'))
        self.ensure_one()
        self.check_access_rule('write')
        if self.stock_done:
            raise UserError(_('Stock done is already set for %s.', self.name))
        warning = self._dist_stock_done_blockers()
        if warning:
            wizard = self.env['dist.stock.done.wizard'].create({'distributor_day_id': self.id, 'warning': warning})
            return {'type': 'ir.actions.act_window', 'res_model': 'dist.stock.done.wizard', 'res_id': wizard.id,
                    'view_mode': 'form', 'target': 'new', 'name': _('Stock done')}
        return self._dist_apply_stock_done(confirmed=False)

    def _dist_apply_stock_done(self, confirmed):
        """Lock vehicle → day (DEC-105), re-check G1–G4 on fresh data, snapshot kept quantities."""
        self.ensure_one()
        self.vehicle_id._dist_lock_van()
        self._dist_lock_versioned()
        if self.stock_done:
            raise UserError(_('Stock done is already set for %s.', self.name))
        warning = self._dist_stock_done_blockers()
        if warning and not confirmed:
            raise UserError(_('The stock situation changed; confirm the warning again.'))
        kept = self.vehicle_id._dist_van_quantities()
        Line = self.env['dist.distributor.day.line'].with_context(dist_system_write=_SYSTEM_TOKEN)
        for line in self.line_ids.with_context(dist_system_write=_SYSTEM_TOKEN):
            line.write({'kept_qty': kept.pop(line.product_id, 0.0)})
        Line.create([{'distributor_day_id': self.id, 'product_id': p.id, 'opening_qty': 0.0, 'kept_qty': q}
                     for p, q in kept.items()])
        self._dist_system().write({'stock_done': True, 'stock_done_by_id': self.env.uid,
                                   'stock_done_on': fields.Datetime.now()})
        self._dist_recompute_state(_('stock done'))           # SM-02-T04 / BR-35
        return True


class DistDistributorDayLine(models.Model):
    """M-14 stock snapshot line (FR-DDY-02). ``kept_qty`` is written by Stock done (not available yet)."""
    _name = 'dist.distributor.day.line'
    _description = 'Distributor-day stock snapshot'
    _order = 'distributor_day_id, product_id'

    distributor_day_id = fields.Many2one('dist.distributor.day', required=True, ondelete='cascade', index=True, readonly=True)
    product_id = fields.Many2one('product.product', required=True, readonly=True)
    uom_id = fields.Many2one(related='product_id.uom_id')
    opening_qty = fields.Float(required=True, readonly=True, digits='Product Unit of Measure')
    kept_qty = fields.Float(readonly=True, digits='Product Unit of Measure')
    company_id = fields.Many2one(related='distributor_day_id.company_id', store=True, index=True)
    warehouse_id = fields.Many2one(related='distributor_day_id.warehouse_id', store=True, index=True)

    _sql_constraints = [('day_product_uniq', 'unique(distributor_day_id, product_id)', 'One snapshot line per product.')]

    @api.model_create_multi
    def create(self, vals_list):
        if not (self.env.su or self.env.context.get('dist_system_write') is _SYSTEM_TOKEN):
            raise UserError(_('Stock snapshot lines are written by the system only.'))
        return super().create(vals_list)

    def write(self, vals):
        if not (self.env.su or self.env.context.get('dist_system_write') is _SYSTEM_TOKEN):
            raise UserError(_('Stock snapshot lines are written by the system only.'))
        return super().write(vals)
