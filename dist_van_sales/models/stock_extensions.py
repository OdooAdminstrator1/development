"""Standard stock documents: van stock guards (FR-SEC-04, SDD-25, SDD-18, FR-STK-06/07, DEC-106)
and the versioned van lock at the standard entry points (architecture §6, DEC-105).

The lock is taken before super() at the user entry points (button_validate, scrap
action_validate/do_scrap, quant action_apply_inventory) and, as a catch-all for any other standard
path (callbacks, returns, kind-less pickings), in stock.move._action_done for moves touching a van
location tree. Taking it twice in one transaction is harmless (same rows, same order).
"""
from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import float_compare

from .dist_common import _SYSTEM_TOKEN, dist_state_label

ADM = 'dist_van_sales.group_dist_admin'
SUP = 'dist_van_sales.group_dist_supervisor'
WHK = 'dist_van_sales.group_dist_keeper'
TRANSFER_KINDS = [('load', 'Load'), ('return', 'Return'), ('sold', 'Sold'), ('sold_reverse', 'Sold reverse'),
                  ('correction', 'Correction')]   # X-08 (the correction kind is used by W-06, D-16)


def _lock_vans_for_locations(env, locations):
    vehicles = env['dist.vehicle']._dist_vehicles_of_locations(locations)
    if vehicles:
        vehicles._dist_lock_van()
    return vehicles


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    # X-06 (Part 03): set by module actions only (top-up, return, Start closing)
    dist_transfer_kind = fields.Selection(TRANSFER_KINDS, string='Distribution transfer', readonly=True, copy=False, index=True)
    dist_distributor_day_id = fields.Many2one('dist.distributor.day', string='Distributor-day', readonly=True, copy=False, index=True)
    # X-07: the transfer's Business Day, indexed (stock.picking).
    dist_business_day_id = fields.Many2one('dist.business.day', string='Business Day', readonly=True, copy=False, index=True)

    _DIST_FIELDS = ('dist_transfer_kind', 'dist_distributor_day_id', 'dist_business_day_id')

    @api.model_create_multi
    def create(self, vals_list):
        if not self._dist_is_system_env():
            for vals in vals_list:
                if any(vals.get(f) for f in self._DIST_FIELDS):
                    raise UserError(_('Distribution transfers are created by the distribution actions only.'))
            self._dist_check_default_links()
        pickings = super().create(vals_list)
        _lock_vans_for_locations(self.env, pickings.location_id | pickings.location_dest_id)   # FR-VEH-04 (b), DEC-116
        return pickings

    def write(self, vals):
        if {'location_id', 'location_dest_id'} & set(vals):
            _lock_vans_for_locations(self.env, self.location_id | self.location_dest_id | self.env['stock.location'].browse(
                [vals[f] for f in ('location_id', 'location_dest_id') if vals.get(f)]))      # FR-VEH-04 (b), DEC-116
        if not self._dist_is_system_env():
            if any(f in vals for f in self._DIST_FIELDS):
                raise UserError(_('The distribution links of a transfer cannot be changed (%s).',
                                  ', '.join(n for n in self.mapped('name') if n) or '-'))
            sold = self.filtered(lambda p: p.dist_transfer_kind == 'sold')
            if set(self._DIST_SOLD_LOCKED) & set(vals) and sold:
                raise UserError(_('The locations, operation type and company of a sold transfer cannot be changed (%s).',
                                  ', '.join(sold.mapped('name'))))
        return super().write(vals)

    def _dist_is_system_env(self):
        return self.env.su or self.env.context.get('dist_system_write') is _SYSTEM_TOKEN

    # ------------------------------------------------------------------ sold transfers (S-3, assignment 18)
    # A `sold` transfer must move exactly the non-cancelled pre-invoice totals of its day (BR-34). Users
    # may reserve, pick, choose lots and packages and validate it in full; demand, products, units,
    # locations and links are server-owned, and cancel / delete / partial validation are refused. The
    # authorized W-04 update runs under the server-only marker.
    _DIST_SOLD_LOCKED = ('location_id', 'location_dest_id', 'picking_type_id', 'company_id')

    def _dist_sold(self):
        return self.filtered(lambda p: p.dist_transfer_kind == 'sold')

    def unlink(self):
        if not self._dist_is_system_env() and self._dist_day_so_deliveries():
            raise UserError(_('A Day Sales Order delivery cannot be deleted (%s).',
                              ', '.join(self._dist_day_so_deliveries().mapped('name'))))
        if not self._dist_is_system_env() and self._dist_sold():
            raise UserError(_('A sold transfer cannot be deleted; cancel the pre-invoices instead (%s).',
                              ', '.join(self._dist_sold().mapped('name'))))
        return super().unlink()

    def action_cancel(self):
        if not self._dist_is_system_env() and self._dist_sold():
            raise UserError(_('A sold transfer cannot be cancelled; cancel the pre-invoices instead (%s).',
                              ', '.join(self._dist_sold().mapped('name'))))
        return super().action_cancel()

    def _dist_check_sold_complete(self):
        """Under the van and day locks: demand per product equals the day's non-cancelled pre-invoice
        totals, and every move is validated at its full demand (no backorder, no partial move)."""
        for picking in self._dist_sold():
            day = picking.dist_distributor_day_id
            moves = picking.move_ids.filtered(lambda m: m.state != 'cancel')
            demand = {}
            for move in moves:
                demand[move.product_id] = demand.get(move.product_id, 0.0) + move.product_uom_qty
            expected = day._dist_sold_quantities()
            if set(demand) != set(expected) or any(float_compare(demand[p], expected[p], precision_rounding=p.uom_id.rounding)
                                                   for p in expected):
                raise UserError(_('The sold transfer %s no longer matches the pre-invoices of %s.', picking.name, day.name))
            for move in moves:
                if float_compare(move.quantity, move.product_uom_qty, precision_rounding=move.product_uom.rounding):
                    raise UserError(_('The sold transfer %s must be validated in full (%s).', picking.name,
                                      move.product_id.display_name))

    def _dist_check_default_links(self):
        filled = self.default_get(list(self._DIST_FIELDS))
        if any(filled.get(f) for f in self._DIST_FIELDS):
            raise UserError(_('Distribution transfers are created by the distribution actions only.'))

    def _dist_is_distribution_picking(self):
        """§8.5: pickings with a distribution kind or on a Distribution Delivery operation type."""
        self.ensure_one()
        if self.dist_transfer_kind:
            return True
        # the operation type link is checked on the picking type itself (no read of the
        # configuration needed by standard stock users)
        return bool(self.picking_type_id.dist_is_delivery_type)

    def _dist_van_locations(self):
        return (self.move_ids.location_id | self.move_ids.location_dest_id | self.move_line_ids.location_id
                | self.move_line_ids.location_dest_id | self.location_id | self.location_dest_id)

    # FR-STK-04: return transfers keep standard validation; the module imposes no ordering rule.
    def button_validate(self):
        """FR-SEC-04 / SDD-25: distribution transfers only by WHK (and ADM); every transfer touching a
        van takes the van lock first, then the module guards are re-checked on fresh data."""
        for picking in self:
            if picking._dist_is_distribution_picking() and not (
                    self.env.user.has_group(WHK) or self.env.user.has_group(ADM) or self.env.su):
                raise AccessError(_('Only a Warehouse Keeper can validate distribution transfers.'))
        # Lock schedule (work package §lock order: BD → vehicle → distributor-day). Every transition of
        # a day (Start closing, Stock done, W-04, Create Day SO, Day SO cancel) locks the day, so a
        # validation whose snapshot predates such a transition fails with 40001 and is retried on fresh
        # data. BD close locks only company → BD (L2); its transfer guard (SM-01-T02 G2) reads the
        # pickings after that lock, and a day can only be Posted after its sold transfer is done.
        _lock_vans_for_locations(self.env, self._dist_van_locations())
        self.mapped('dist_distributor_day_id')._dist_lock_versioned()
        for picking in self:
            day = picking.dist_distributor_day_id
            if picking.dist_transfer_kind == 'load' and day and day.business_day_id.state != 'open':   # BR-06
                raise UserError(_('The load transfer %(picking)s can be validated only while its Business Day is open '
                                  '(%(bd)s is %(state)s).', picking=picking.name, bd=day.business_day_id.name,
                                  state=dist_state_label(day.business_day_id)))
            if picking.dist_transfer_kind == 'load' and day and day.state != 'open':
                raise UserError(_('The load transfer %(picking)s can be validated only while its distributor-day is Open '
                                  '(%(day)s is %(state)s).', picking=picking.name, day=day.name,
                                  state=dist_state_label(day)))
        self._dist_check_sold_complete()
        self._dist_check_day_so_delivery()
        return super().button_validate()

    # SM-06-G6 (DEC-115 D-15): a Day SO delivery is neither cancelled nor deleted, its moves are never cancelled
    # (no validation that drops the undelivered rest); returns of it take the Business Day lock and are refused once
    # that BD is closed (corrections then go through W-06)
    def _dist_day_so_deliveries(self):
        return self.filtered(lambda p: p.picking_type_id.dist_is_delivery_type and p.sale_id.dist_is_day_so
                             and p.picking_type_code == 'outgoing' and not p.return_id)

    def _dist_day_so_returns(self):
        return self.filtered(lambda p: p.return_id and p.return_id._dist_day_so_deliveries())

    def _dist_check_day_so_return(self):
        """Lock the Business Day of each Day SO return (DEC-105 order: BD first) and refuse it after close."""
        returns = self._dist_day_so_returns()
        if not returns:
            return
        days = returns.return_id.sale_id.dist_business_day_id
        days._dist_lock_versioned()
        for picking in returns:
            if picking.return_id.sale_id.dist_business_day_id.state != 'open':
                raise UserError(_('The Business Day of %s is closed; record the return as a correction.', picking.return_id.sale_id.name))

    def action_cancel(self):
        if not self._dist_is_system_env() and self._dist_day_so_deliveries():
            raise UserError(_('A Day Sales Order delivery cannot be cancelled; deliver it (%s).',
                              ', '.join(self._dist_day_so_deliveries().mapped('name'))))
        return super().action_cancel()

    def _dist_check_day_so_delivery(self):
        """SM-06-G4 / BR-09 / FR-SO-10: a Day SO delivery is validated only after every ``sold`` transfer of
        the Day SO's distributor-days is done."""
        for picking in self:
            # only distribution delivery pickings can belong to a Day SO; ordinary deliveries are not read further
            # (a stock user without sales rights validates them as in standard)
            if not picking.picking_type_id.dist_is_delivery_type or not picking.sale_id:
                continue
            order = picking.sale_id
            if not order.dist_is_day_so:
                continue
            waiting = self.env['stock.picking'].search([('dist_distributor_day_id', 'in', order.dist_distributor_day_ids.ids),
                                                        ('dist_transfer_kind', '=', 'sold'), ('state', '!=', 'done')])
            if waiting:
                raise UserError(_('Validate the van transfers first: %s.', ', '.join(waiting.mapped('name'))))


class StockPickingType(models.Model):
    _inherit = 'stock.picking.type'

    dist_config_ids = fields.One2many('dist.warehouse.config', 'delivery_picking_type_id')
    dist_is_delivery_type = fields.Boolean(compute='_compute_dist_is_delivery_type', compute_sudo=True)

    def _compute_dist_is_delivery_type(self):
        for pt in self:
            pt.dist_is_delivery_type = bool(pt.dist_config_ids)


class StockMove(models.Model):
    _inherit = 'stock.move'

    _DIST_SOLD_MOVE_LOCKED = ('product_id', 'product_uom_qty', 'product_uom', 'location_id', 'location_dest_id',
                              'picking_id', 'company_id')
    # a completed sold transfer is frozen: standard Odoo would otherwise rewrite its done lines and quants
    _DIST_SOLD_DONE_LOCKED = ('quantity', 'move_line_ids', 'lot_ids', 'picked', 'state')

    def _dist_is_system_move(self):
        return self.env.su or self.env.context.get('dist_system_write') is _SYSTEM_TOKEN

    def _dist_sold_moves(self):
        return self.filtered(lambda m: m.picking_id.dist_transfer_kind == 'sold')

    @api.model_create_multi
    def create(self, vals_list):
        """No user move on a sold transfer — also when the picking comes from an effective default
        (context ``default_picking_id``, user defaults) rather than from the values (assignment 19)."""
        if not self._dist_is_system_move():
            default = self.default_get(['picking_id']).get('picking_id') if any('picking_id' not in v for v in vals_list) else False
            ids = [v['picking_id'] if 'picking_id' in v else default for v in vals_list]
            sold = self.env['stock.picking'].browse([i for i in ids if i])._dist_sold()
            if sold:
                raise UserError(_('Lines cannot be added to a sold transfer (%s).', ', '.join(sold.mapped('name'))))
        moves = super().create(vals_list)
        # FR-VEH-04 (b) (DEC-116, D-24): a move from or to a van serializes with a home-warehouse change
        _lock_vans_for_locations(self.env, moves.location_id | moves.location_dest_id)
        return moves

    def write(self, vals):
        if {'location_id', 'location_dest_id'} & set(vals):
            _lock_vans_for_locations(self.env, self.location_id | self.location_dest_id | self.env['stock.location'].browse(
                [vals[f] for f in ('location_id', 'location_dest_id') if vals.get(f)]))      # FR-VEH-04 (b), DEC-116
        if not self._dist_is_system_move():
            if set(self._DIST_SOLD_MOVE_LOCKED) & set(vals) and self._dist_sold_moves():
                raise UserError(_('The products, quantities and locations of a sold transfer are set by its pre-invoices '
                                  '(%s).', ', '.join(self._dist_sold_moves().picking_id.mapped('name'))))
            done = self._dist_sold_moves().filtered(lambda m: m.state == 'done')
            if set(self._DIST_SOLD_DONE_LOCKED) & set(vals) and done:
                raise UserError(_('A completed sold transfer cannot be changed; cancel the pre-invoice to reverse a sale (%s).',
                                  ', '.join(done.picking_id.mapped('name'))))
            target = self.env['stock.picking'].browse(vals['picking_id']) if vals.get('picking_id') else None
            if target and target._dist_sold():
                raise UserError(_('Lines cannot be added to a sold transfer (%s).', target.name))
        return super().write(vals)

    def unlink(self):
        if not self._dist_is_system_move() and self._dist_sold_moves():
            raise UserError(_('Lines of a sold transfer cannot be deleted (%s).',
                              ', '.join(self._dist_sold_moves().picking_id.mapped('name'))))
        return super().unlink()

    def _action_cancel(self):
        if not self._dist_is_system_move() and self._dist_sold_moves():
            raise UserError(_('A sold transfer cannot be cancelled; cancel the pre-invoices instead (%s).',
                              ', '.join(self._dist_sold_moves().picking_id.mapped('name'))))
        if not self._dist_is_system_move() and self.picking_id._dist_day_so_deliveries():
            # also the "no backorder" validation, which cancels the undelivered rest (SM-06-G6, D-15)
            raise UserError(_('Quantities of a Day Sales Order delivery cannot be cancelled; deliver them or keep a '
                              'backorder (%s).', ', '.join(self.picking_id._dist_day_so_deliveries().mapped('name'))))
        return super()._action_cancel()

    def _action_done(self, cancel_backorder=False):
        """Catch-all: any standard path that completes moves touching a van takes the van lock first.
        Moves of a sold transfer complete only at their full demand (no split into a backorder). A return of a Day SO
        delivery takes its Business Day lock first and is refused after close (SM-06-G6)."""
        self.picking_id._dist_check_day_so_return()
        if cancel_backorder and not self._dist_is_system_move():
            # SM-06-G6 (D-15): "no backorder" completes a Day SO delivery move at a lower quantity and drops the rest
            for move in self.filtered(lambda m: m.state not in ('done', 'cancel') and m.picking_id._dist_day_so_deliveries()):
                if not move.picked or float_compare(move.quantity, move.product_uom_qty,
                                                    precision_rounding=move.product_uom.rounding) < 0:
                    raise UserError(_('Quantities of a Day Sales Order delivery cannot be cancelled; deliver them or keep a '
                                      'backorder (%s).', move.picking_id.name))
        _lock_vans_for_locations(self.env, self.location_id | self.location_dest_id
                                 | self.move_line_ids.location_id | self.move_line_ids.location_dest_id)
        if not self._dist_is_system_move():
            sold = self._dist_sold_moves().filtered(lambda m: m.state not in ('cancel', 'done'))
            for move in sold:
                if float_compare(move.quantity, move.product_uom_qty, precision_rounding=move.product_uom.rounding):
                    raise UserError(_('The sold transfer %s must be validated in full (%s).', move.picking_id.name,
                                      move.product_id.display_name))
            # every completion path: all open moves of the transfer together, and the per-product totals
            # equal the day's non-cancelled pre-invoices (BR-34); the van lock above serializes with W-04
            for picking in sold.picking_id:
                if picking.move_ids.filtered(lambda m: m.state not in ('cancel', 'done')) - self:
                    raise UserError(_('The sold transfer %s must be validated in full.', picking.name))
                picking._dist_check_sold_complete()
        return super()._action_done(cancel_backorder=cancel_backorder)


class StockMoveLine(models.Model):
    _inherit = 'stock.move.line'

    def _dist_sold_picking_of_line(self):
        return (self.move_id.picking_id or self.picking_id)._dist_sold()

    def _dist_check_sold_lines(self):
        """Detailed operations of a sold transfer: lots, packages and quantities are free; the product
        and the van → Delivery direction are fixed. Lines entered on the picking without a move (re-selected
        detailed operations) must name one of its products; a completed sold transfer takes no line."""
        Location = self.env['stock.location']
        for line in self:
            picking = line._dist_sold_picking_of_line()
            if not picking:
                continue
            if picking.state == 'done' or line.move_id.state == 'done':
                raise UserError(_('A completed sold transfer cannot be changed; cancel the pre-invoice to reverse a sale (%s).',
                                  picking.name))
            move = line.move_id
            products = move.product_id if move else picking.move_ids.filtered(lambda m: m.state != 'cancel').product_id
            source = move.location_id if move else picking.location_id
            dest = move.location_dest_id if move else picking.location_dest_id
            if line.product_id not in products or line.location_id not in Location.search([('id', 'child_of', source.id)]) \
                    or line.location_dest_id not in Location.search([('id', 'child_of', dest.id)]):
                raise UserError(_('The sold transfer %(picking)s moves its products from the van to the Delivery location '
                                  'only (%(product)s).', picking=picking.name, product=line.product_id.display_name))

    def _dist_is_system_line(self):
        return self.env.su or self.env.context.get('dist_system_write') is _SYSTEM_TOKEN

    @api.model_create_multi
    def create(self, vals_list):
        if not self._dist_is_system_line():
            # a line on a completed sold transfer would change quants at once (standard create of a done
            # line); refuse it before anything is written, effective defaults included
            absent = [f for f in ('picking_id', 'move_id') if any(f not in v for v in vals_list)]
            defaults = self.default_get(absent) if absent else {}
            for vals in vals_list:
                move = self.env['stock.move'].browse(vals.get('move_id', defaults.get('move_id')) or [])
                picking = move.picking_id or self.env['stock.picking'].browse(vals.get('picking_id', defaults.get('picking_id')) or [])
                if picking._dist_sold() and (picking.state == 'done' or move.state == 'done'):
                    raise UserError(_('A completed sold transfer cannot be changed; cancel the pre-invoice to reverse a sale '
                                      '(%s).', picking.name))
        lines = super().create(vals_list)
        if not self._dist_is_system_line():
            lines._dist_check_sold_lines()
        return lines

    _DIST_DONE_LINE_LOCKED = ('quantity', 'product_id', 'location_id', 'location_dest_id', 'lot_id', 'lot_name', 'package_id',
                              'result_package_id', 'owner_id', 'product_uom_id', 'move_id', 'picking_id', 'quant_id')

    def write(self, vals):
        if not self._dist_is_system_line() and set(self._DIST_DONE_LINE_LOCKED) & set(vals) and self.filtered(
                lambda l: l._dist_sold_picking_of_line() and l.state == 'done'):
            raise UserError(_('A completed sold transfer cannot be changed; cancel the pre-invoice to reverse a sale (%s).',
                              ', '.join(self.picking_id.mapped('name'))))
        res = super().write(vals)
        if {'product_id', 'location_id', 'location_dest_id', 'move_id', 'picking_id'} & set(vals) and not self._dist_is_system_line():
            self._dist_check_sold_lines()
        return res


class StockReturnPicking(models.TransientModel):
    _inherit = 'stock.return.picking'

    def _create_returns(self):
        """A done sold transfer is reversed only by pre-invoice cancellation (draft sold_reverse,
        SM-03-T05); a standard return would put stock back in the van while the sale stays valid."""
        if self.picking_id.dist_transfer_kind in ('sold', 'sold_reverse'):
            raise UserError(_('This transfer cannot be returned; cancel the pre-invoice to reverse a sale.'))
        delivery = self.picking_id._dist_day_so_deliveries()
        if delivery:                                    # SM-06-G6 (D-15): under the BD lock, while the BD is open
            bd = delivery.sale_id.dist_business_day_id
            bd._dist_lock_versioned()
            if bd.state != 'open':
                raise UserError(_('The Business Day of %s is closed; record the return as a correction.', delivery.sale_id.name))
        return super()._create_returns()


class StockQuant(models.Model):
    _inherit = 'stock.quant'

    def action_apply_inventory(self):
        """Assignment 17: van stock is never applied through the standard Apply, Apply All, conflict
        or automatic (auto-apply) paths — for every user, Inventory Administrators and the superuser
        included. The single rule lives in ``_apply_inventory`` (van_count.py); refusing here as well
        gives the clear message before any standard wizard opens. Ordinary quants are untouched."""
        self._dist_refuse_van_apply()
        return super().action_apply_inventory()


class StockScrap(models.Model):
    _inherit = 'stock.scrap'

    dist_distributor_day_id = fields.Many2one('dist.distributor.day', string='Distributor-day', readonly=True, copy=False, index=True)
    dist_business_day_id = fields.Many2one('dist.business.day', string='Business Day', readonly=True, copy=False, index=True)
    dist_scrap_reason_ids = fields.Many2many('dist.scrap.reason', string='Distribution reasons', copy=False)
    dist_is_van_scrap = fields.Boolean(compute='_compute_dist_is_van_scrap')

    @api.depends('location_id')
    def _compute_dist_is_van_scrap(self):
        for scrap in self:
            scrap.dist_is_van_scrap = bool(self.env['dist.vehicle']._dist_vehicles_of_locations(scrap.location_id))

    # BR-37 / INT-ODOO-03: van damages are standard stock.scrap drafts (WHK) with dist.scrap.reason, validated by
    # SUP/ADM; the cost stays with the company.
    def _dist_check_van_scrap(self):
        """FR-STK-06 / SDD-18: van scraps validated by SUP/ADM only; FR-STK-07 (DEC-106): at least one
        distribution scrap reason. Ordinary scraps keep standard validation."""
        for scrap in self:
            if not self.env['dist.vehicle']._dist_vehicles_of_locations(scrap.location_id):
                continue
            if not (self.env.user.has_group(SUP) or self.env.user.has_group(ADM) or self.env.su):
                raise AccessError(_('Only a Supervisor can validate damaged/lost scraps.'))
            if not scrap.dist_scrap_reason_ids:
                raise UserError(_('Choose at least one distribution scrap reason for %s.', scrap.name))

    @api.model
    def _dist_prepare_links(self, vals, scraps=None):
        """FR-STK-05: a scrap may be linked to a distributor-day the caller can read, that is not
        posted, whose vehicle location contains the scrap's source. The Business Day link is derived."""
        if 'dist_business_day_id' in vals and not (self.env.su or self.env.context.get('dist_system_write') is _SYSTEM_TOKEN)                 and vals.get('dist_business_day_id') and                 'dist_distributor_day_id' not in vals:
            raise UserError(_('The Business Day of a scrap follows its distributor-day.'))
        if 'dist_distributor_day_id' not in vals:
            return vals
        day = self.env['dist.distributor.day'].browse(vals['dist_distributor_day_id'])
        vals['dist_business_day_id'] = day.business_day_id.id or False
        if not day:
            return vals
        day.check_access_rule('read')
        if day.state == 'posted' or day.business_day_id.state == 'closed':
            raise UserError(_('The distributor-day %s does not accept new scraps.', day.name))
        locations = [vals['location_id']] if vals.get('location_id') else (scraps.location_id.ids if scraps else [])
        if not locations:
            locations = [self.default_get(['location_id']).get('location_id')]
        tree = self.env['stock.location'].search([('id', 'child_of', day.vehicle_location_id.id)])
        if any(loc not in tree.ids for loc in locations):
            raise UserError(_('A scrap linked to %s must take stock from its vehicle location.', day.name))
        return vals

    @api.model_create_multi
    def create(self, vals_list):
        prepared = []
        for vals in vals_list:
            vals = dict(vals)
            absent = [f for f in ('dist_distributor_day_id', 'dist_business_day_id', 'location_id') if f not in vals]
            defaults = self.default_get(absent) if absent else {}  # effective values incl. context defaults
            for name in ('dist_distributor_day_id', 'dist_business_day_id', 'location_id'):
                if defaults.get(name):
                    vals[name] = defaults[name]
            prepared.append(self._dist_prepare_links(vals))
        return super().create(prepared)

    def write(self, vals):
        if {'dist_distributor_day_id', 'dist_business_day_id'} & set(vals) or (
                'location_id' in vals and self.filtered('dist_distributor_day_id')):
            if 'dist_distributor_day_id' not in vals and self.dist_distributor_day_id:
                vals = dict(vals, dist_distributor_day_id=self[:1].dist_distributor_day_id.id)
            vals = self._dist_prepare_links(dict(vals), scraps=self)
        return super().write(vals)

    def action_validate(self):
        _lock_vans_for_locations(self.env, self.location_id)
        self._dist_check_van_scrap()
        return super().action_validate()

    def do_scrap(self):
        _lock_vans_for_locations(self.env, self.location_id)
        self._dist_check_van_scrap()
        return super().do_scrap()
