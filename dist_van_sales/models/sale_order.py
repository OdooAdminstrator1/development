"""Step 6 (assignment 21): Day Sales Orders on the standard ``sale.order`` (SM-06, FR-SO-*, X-11…X-15).

* SM-06-G1: a Day SO (X-11/X-12) is created only by "Create Day SO" (``dist.business.day.action_create_day_so``)
  under the module-private ``_DAY_SO_TOKEN``; it cannot be sent over RPC. X-11 and X-15 of an ordinary SO are
  written only by the correction workflow (W-06 extra SO, DEC-115 D-16a) under the module sentinel; such an SO is
  never a Day SO.
* SM-06-G3 / BR-43: Day SO lines are locked for every user (product, quantity, UoM, price, tax, route, discount)
  incl. creation and removal; the header fields warehouse, customer, company and pricelist are locked too (DEC-115
  D-14, refused on the server); ordinary SOs keep the standard behaviour.
* FR-SO-09: confirm only by ADM, SUP, ACC, through the standard ``action_confirm``.
* SM-06-G2 / SM-02-T10 / FR-SO-11: cancel by SUP/ADM from Draft or Sent (DEC-115 D-11); the distributor-days
  return to Cleared. SM-06-G5 (D-12): cancelled Day SOs stay linked for audit (SM-01-T02): no reset to draft (it
  would break the one-Day-SO partition, BR-14), no deletion, and a copy is an ordinary SO.
* SM-06-G4 / BR-09: the Day SO delivery is validated only after the ``sold`` transfers of its days are done
  (``stock_extensions.StockPicking.button_validate``).
No ``sudo()`` and no accounting record is created here (FR-SO-12).
"""
from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from .dist_common import _SYSTEM_TOKEN, dist_state_label

ADM = 'dist_van_sales.group_dist_admin'
SUP = 'dist_van_sales.group_dist_supervisor'
ACC = 'dist_van_sales.group_dist_accountant'

# Module-private token of the Create Day SO service (not JSON-serializable; a string of the same key is refused).
_DAY_SO_TOKEN = object()
_DAY_SO_KEY = 'dist_day_so'


def dist_day_so_context(env):
    return {_DAY_SO_KEY: _DAY_SO_TOKEN}


def _is_day_so_service(env):
    return env.context.get(_DAY_SO_KEY) is _DAY_SO_TOKEN


_CORRECTION_SO_FIELDS = {'dist_business_day_id', 'dist_correction_of_day_id'}


def _is_correction_write(env, vals):
    """W-06 extra SO (D-16a): only X-11/X-15 under the module sentinel, with the Day SO flag explicitly False (so no
    context default can set it)."""
    return env.context.get('dist_system_write') is _SYSTEM_TOKEN and 'dist_is_day_so' in vals         and not vals['dist_is_day_so'] and set(vals) & set(SaleOrder._DIST_SO_FIELDS) - {'dist_is_day_so'} <= _CORRECTION_SO_FIELDS


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    _DIST_SO_FIELDS = ('dist_business_day_id', 'dist_is_day_so', 'dist_correction_of_day_id')

    dist_business_day_id = fields.Many2one('dist.business.day', string='Business Day', index=True, readonly=True,  # X-11
                                           copy=False)
    dist_is_day_so = fields.Boolean(string='Day Sales Order', readonly=True, copy=False, index=True)          # X-12
    dist_distributor_day_ids = fields.One2many('dist.distributor.day', 'sale_order_id',                         # X-13
                                               string='Distributor-days', readonly=True)
    dist_sold_transfer_count = fields.Integer(string='Van transfers', compute='_compute_dist_sold_transfer_count')  # X-14
    dist_correction_of_day_id = fields.Many2one('dist.business.day', string='Correction of', readonly=True,     # X-15
                                                copy=False, index=True)

    def _dist_sold_transfers(self):
        self.ensure_one()
        return self.env['stock.picking'].search([('dist_distributor_day_id', 'in', self.dist_distributor_day_ids.ids),
                                                 ('dist_transfer_kind', 'in', ('sold', 'sold_reverse'))])

    def _compute_dist_sold_transfer_count(self):
        for order in self:
            order.dist_sold_transfer_count = len(order._dist_sold_transfers()) if order.dist_is_day_so else 0

    # ------------------------------------------------------------------ SM-06-G1 (create / write)
    @api.model_create_multi
    def create(self, vals_list):
        if not _is_day_so_service(self.env):
            defaults = self.default_get(list(self._DIST_SO_FIELDS))
            if any((vals.get(f) or defaults.get(f)) and not _is_correction_write(self.env, vals)
                   for vals in vals_list for f in self._DIST_SO_FIELDS):
                raise UserError(_('Day Sales Orders are created by Create Day SO only.'))
        return super().create(vals_list).with_env(self.env)

    _DIST_HEADER_LOCKED = ('warehouse_id', 'partner_id', 'company_id', 'pricelist_id')          # SM-06-G3 (D-14)

    def write(self, vals):
        if not _is_day_so_service(self.env) and set(self._DIST_HEADER_LOCKED) & set(vals):
            locked = [f for f in self._DIST_HEADER_LOCKED if f in vals]
            for order in self.filtered('dist_is_day_so'):
                if any(order._fields[f].convert_to_write(order[f], order) != vals[f] for f in locked):
                    raise UserError(_('The warehouse, customer, company and pricelist of a Day Sales Order are locked (%s).',
                                      order.name))
        if not _is_day_so_service(self.env) and set(self._DIST_SO_FIELDS) & set(vals) and not (
                _is_correction_write(self.env, vals) and not self.filtered('dist_is_day_so')):
            raise UserError(_('Day Sales Orders are created by Create Day SO only.'))
        return super().write(vals)

    def copy_data(self, default=None):
        """A copy of a Day SO is an ordinary draft SO (X-11/X-12/X-15 are copy=False); recorded effect."""
        return super().copy_data(default)

    def unlink(self):
        if self.filtered('dist_is_day_so'):
            raise UserError(_('Day Sales Orders cannot be deleted; a cancelled Day SO stays linked for audit (%s).',
                              ', '.join(self.filtered('dist_is_day_so').mapped('name'))))
        return super().unlink()

    # ------------------------------------------------------------------ FR-SO-09 confirm
    def action_confirm(self):
        if self.filtered('dist_is_day_so') and not any(self.env.user.has_group(g) for g in (ADM, SUP, ACC)):
            raise AccessError(_('Only a Distribution Admin, a Supervisor or an Accountant can confirm a Day Sales Order.'))
        return super().action_confirm()

    # ------------------------------------------------------------------ SM-06-G2 / SM-02-T10 cancel
    def _dist_check_cancel_caller(self):
        if not (self.env.user.has_group(SUP) or self.env.user.has_group(ADM)):
            raise AccessError(_('Only a Supervisor or a Distribution Admin can cancel a Day Sales Order.'))

    def action_cancel(self):
        day_sos = self.filtered('dist_is_day_so')
        if day_sos:
            day_sos._dist_check_cancel_caller()
            day_sos._dist_check_cancel_state()
            if day_sos == self:
                # a Sent Day SO is an unconfirmed quotation of the generic Distribution Customer: no customer
                # cancellation e-mail wizard (DEC-115 D-11)
                return super(SaleOrder, self.with_context(disable_cancel_warning=True)).action_cancel()
        return super().action_cancel()

    def _dist_check_cancel_state(self):
        """SM-06-G2 / SDD-23 (DEC-115 D-11): Draft or Sent; a confirmed Day SO never takes this path."""
        for order in self:
            if order.state not in ('draft', 'sent'):
                raise UserError(_('A Day Sales Order can be cancelled only while it is a draft or sent quotation '
                                  '(%(order)s is %(state)s).', order=order.name, state=dist_state_label(order)))

    def _action_cancel(self):
        """Reached from ``action_cancel`` and from the standard cancel wizard. Caller, scope, locks (BD, then
        the order's distributor-days ascending, both versioned), guards re-read, ``super()``, effect."""
        day_sos = self.filtered('dist_is_day_so')
        if not day_sos:
            return super()._action_cancel()
        day_sos._dist_check_cancel_caller()
        day_sos.check_access_rights('write')
        day_sos.check_access_rule('write')
        days = day_sos.mapped('dist_distributor_day_ids')
        days.check_access_rule('read')
        day_sos.mapped('dist_business_day_id')._dist_lock_versioned()
        days._dist_lock_versioned()
        day_sos.invalidate_recordset()
        day_sos._dist_check_cancel_state()
        days = day_sos.mapped('dist_distributor_day_ids')
        for day in days:
            if day.state != 'posted':
                raise UserError(_('The distributor-day %(day)s is %(state)s, not posted.', day=day.name, state=day.state))
        res = super()._action_cancel()
        days._dist_system().write({'state': 'cleared', 'sale_order_id': False})            # SM-02-T10
        for day in days:
            day.message_post(body=_('Day Sales Order %s cancelled; the distributor-day is Cleared again.', day_sos[:1].name))
        return res

    def action_draft(self):
        cancelled = self.filtered(lambda o: o.dist_is_day_so and o.state == 'cancel')
        if cancelled:
            raise UserError(_('A cancelled Day Sales Order cannot be reset (%s); its distributor-days are posted again '
                              'with Create Day SO.', ', '.join(cancelled.mapped('name'))))
        return super().action_draft()

    # ------------------------------------------------------------------ FR-SO-07 smart buttons
    def action_dist_open_business_day(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': 'dist.business.day', 'view_mode': 'form',
                'res_id': self.dist_business_day_id.id}

    def action_dist_open_distributor_days(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': _('Distributor-days'), 'res_model': 'dist.distributor.day',
                'view_mode': 'tree,form', 'domain': [('sale_order_id', '=', self.id)]}

    def action_dist_open_sold_transfers(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': _('Van transfers'), 'res_model': 'stock.picking',
                'view_mode': 'tree,form', 'domain': [('id', 'in', self._dist_sold_transfers().ids)]}


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    _DIST_LINE_LOCKED = ('product_id', 'product_uom_qty', 'product_uom', 'price_unit', 'tax_id', 'route_id', 'discount',
                         'order_id', 'product_packaging_id', 'product_packaging_qty', 'display_type', 'product_template_id')

    def _dist_refuse_day_so(self, orders):
        if not _is_day_so_service(self.env) and orders.filtered('dist_is_day_so'):
            raise UserError(_('The lines of a Day Sales Order are locked (%s).',
                              ', '.join(orders.filtered('dist_is_day_so').mapped('name'))))

    @api.model_create_multi
    def create(self, vals_list):
        default_order = self.env.context.get('default_order_id')
        order_ids = [v.get('order_id') or default_order for v in vals_list]
        self._dist_refuse_day_so(self.env['sale.order'].browse([o for o in order_ids if isinstance(o, int)]))
        return super().create(vals_list)

    # FR-SO-08: Day SO lines are locked against user changes (SM-06-G3).
    def write(self, vals):
        if set(self._DIST_LINE_LOCKED) & set(vals):
            orders = self.order_id
            if vals.get('order_id'):
                orders |= self.env['sale.order'].browse(vals['order_id'])
            self._dist_refuse_day_so(orders)
        return super().write(vals)

    def unlink(self):
        self._dist_refuse_day_so(self.order_id)
        return super().unlink()
