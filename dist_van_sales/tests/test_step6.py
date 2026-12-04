"""Step 6 (assignment 21): Day Sales Orders (SM-02-T09/T10, SM-06-G1…G4, FR-SO-01…11, BR-09/13/14/18/19/21/43,
RR-04e, X-11…X-15, M-12/M-13/M-15/M-17, X-22) and the Business Day close (SM-01-T02, FR-BD-04, BR-01, DEC-106,
DEC-107, DEC-110) behind ``DIST_BD_CLOSE_ENABLED`` (off in this build; the close tests patch it on)."""
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from odoo.addons.dist_van_sales.models import day_so_service
from .test_step5 import ENABLED, Step5Common

CLOSE = patch.object(day_so_service, 'DIST_BD_CLOSE_ENABLED', True)


class Step6Common(Step5Common):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.whk2 = new_test_user(cls.env, login='dist_s6_whk2', groups='dist_van_sales.group_dist_keeper',
                                 company_id=cls.c1.id, company_ids=[(6, 0, cls.c1.ids)])
        cls.whk2.dist_allowed_warehouse_ids = [(6, 0, cls.wh2.ids)]
        cls.salesman = cls.sales                      # plain sales user without a distribution role

    def _clear(self, day=None, user=None):
        """Start closing, validate the sold transfer, Stock done: a credit/zero-cash day becomes Cleared."""
        day = day or self.day
        user = user or (self.whk if day.warehouse_id == self.wh1 else self.adm)
        day.with_user(user).action_start_closing()
        sold = day._dist_sold_picking()
        if sold:
            self._validate(sold, user=user)
        day.with_user(user).action_stock_done()
        self.assertEqual(day.state, 'cleared', day.name)
        return day

    def _day2(self, qty=1):
        day2 = self.env['dist.distributor.day'].with_user(self.adm).create({'business_day_id': self.bd.id, 'distributor_id': self.d2.id})
        self.env['stock.quant']._update_available_quantity(self.prod_a, self.v2.location_id, 4)
        inv = self._sale(qty, day=day2, retailer=self.rt_r2) if qty else None
        return day2, inv

    def _create_day_so(self, user=None):
        return self.bd.with_user(user or self.sup).action_create_day_so()

    def _deliver(self, order):
        picking = order.picking_ids.filtered(lambda p: p.state not in ('done', 'cancel'))
        user = self.whk if order.warehouse_id == self.wh1 else self.adm
        self._validate(picking, user=user)
        return picking


@tagged('post_install', '-at_install')
class TestDaySoCreate(Step6Common):

    def test_create_day_so_lines_and_totals(self):
        """X-14 / INT-ODOO-04 / FR-SO-02 / FR-SO-03 / FR-SO-04 / FR-SO-05, SDD-07/08, SM-02-T09, BR-13: one draft Day
        SO per warehouse; one line per (product, base price); total = pre-invoice total; the day becomes Posted with
        its Day SO; no account.move created."""
        a = self._sale(2)
        b = self._sale(1)
        c = self._sale(1, price=self.price_a + 10)
        self._clear()
        moves_before = self.env['account.move'].search_count([])
        action = self._create_day_so()
        order = self.env['sale.order'].search(action['domain'])
        self.assertEqual(len(order), 1)
        config = self.env['dist.warehouse.config'].search([('warehouse_id', '=', self.wh1.id)])
        self.assertEqual((order.state, order.dist_is_day_so, order.dist_business_day_id, order.warehouse_id, order.partner_id,
                          order.pricelist_id, order.origin),
                         ('draft', True, self.bd, self.wh1, self.customer, self.c1.dist_pricelist_id, '%s/%s' % (self.bd.name, self.wh1.code)))
        self.assertEqual(sorted((l.price_unit, l.product_uom_qty) for l in order.order_line),
                         sorted([(self.price_a, 3.0), (self.price_a + 10, 1.0)]))
        self.assertEqual({(l.route_id, l.tax_id, l.product_uom) for l in order.order_line},
                         {(config.delivery_route_id, self.tax, self.prod_a.uom_id)})
        self.assertEqual(order.currency_id.compare_amounts(order.amount_total, sum((a | b | c).mapped('amount_total'))), 0)
        self.assertEqual((self.day.state, self.day.sale_order_id, a.sale_order_id, self.bd.sale_order_ids), ('posted', order, order, order))
        self.assertEqual(self.env['account.move'].search_count([]), moves_before)          # FR-SO-12
        self.assertEqual(order.dist_sold_transfer_count, 1)                                 # FR-SO-07

    def test_zero_sales_and_nothing_to_post(self):
        """SDD-02 / FR-SO-05 / FR-SO-06 / BR-14: a zero-sales day is Posted without an SO; a second press
        creates nothing."""
        self._clear()
        action = self._create_day_so()
        self.assertEqual((action['tag'], self.day.state, self.day.sale_order_id.id), ('display_notification', 'posted', False))
        action = self._create_day_so()
        self.assertEqual(action['params']['message'], 'Nothing to post.')
        self.assertFalse(self.bd.sale_order_ids)

    def test_pending_and_closing_days_excluded(self):
        """BR-13 / BR-18 / BR-21: only Cleared days; a day waiting for cash stays out until it clears; a second
        press then creates a second SO of the same warehouse (TS-16)."""
        self._sale(1)
        self._clear()
        day2, _inv = self._day2()
        self._create_day_so(self.adm)
        self.assertEqual(day2.state, 'open')
        self.assertFalse(day2.sale_order_id)
        first = self.day.sale_order_id
        self._clear(day2)
        self._create_day_so(self.adm)
        self.assertTrue(day2.sale_order_id)
        self.assertNotEqual(day2.sale_order_id, first)

    def test_warehouses_and_scope(self):
        """BR-19 / FR-SO-01: WH1 and WH2 → two SOs; a supervisor of WH1 posts only WH1."""
        self._sale(1)
        self._clear()
        day2, _inv = self._day2()
        self._clear(day2)
        self._create_day_so(self.sup)
        self.assertEqual((self.day.state, day2.state), ('posted', 'cleared'))
        self._create_day_so(self.adm)
        self.assertEqual(day2.state, 'posted')
        self.assertEqual(set(self.bd.sale_order_ids.mapped('warehouse_id')), {self.wh1, self.wh2})
        self.assertEqual(len(self.bd.sale_order_ids), 2)

    def test_rounding_mismatch_creates_nothing(self):
        """FR-SO-04 (remedy ISSUE-28 not decided): a mismatch raises and nothing is written (FIXTURE-ONLY total)."""
        self._sale(2)
        self._clear()
        BusinessDay = type(self.env['dist.business.day'])
        original = BusinessDay._dist_day_so_expected_total
        with patch.object(BusinessDay, '_dist_day_so_expected_total', lambda bd, inv: original(bd, inv) + 0.01):
            with self.assertRaisesRegex(UserError, 'nothing was created'), self.env.cr.savepoint():
                self._create_day_so()
        self.env.invalidate_all()
        self.assertEqual((self.day.state, self.day.sale_order_id.id), ('cleared', False))
        self.assertFalse(self.env['sale.order'].search([('dist_business_day_id', '=', self.bd.id)]))

    def test_create_guards(self):
        """FR-BD-07 / SM-02-T09 G2 and roles: refused on a closed BD and for WHK, CSH, ACC."""
        for user in (self.whk, self.csh, self.acc):
            with self.assertRaises(AccessError):
                self._create_day_so(user)
        self._clear()
        self.bd._dist_system().write({'state': 'closed'})
        with self.assertRaisesRegex(UserError, r'Create Day SO needs an open Business Day \(.* is Closed\)'):
            self._create_day_so()


@tagged('post_install', '-at_install')
class TestDaySoGuards(Step6Common):

    def setUp(self):
        super().setUp()
        self._sale(2)
        self._clear()
        self._create_day_so()
        self.order = self.day.sale_order_id

    def test_g1_creation_only_by_service(self):
        """SM-06-G1 / ISSUE-16: a direct create or write of X-11/X-12/X-15, a string token, or a context default
        are refused; a copy is an ordinary SO whose lines are editable."""
        SO = self.env['sale.order'].with_user(self.sup)
        vals = {'partner_id': self.customer.id, 'warehouse_id': self.wh1.id}
        for extra, ctx in (({'dist_is_day_so': True}, {}), ({'dist_business_day_id': self.bd.id}, {}),
                           ({'dist_is_day_so': True}, {'dist_day_so': 'forged'}), ({}, {'default_dist_is_day_so': True}),
                           ({'dist_correction_of_day_id': self.bd.id}, {})):
            with self.assertRaisesRegex(UserError, 'created by Create Day SO only'):
                SO.with_context(**ctx).create(dict(vals, **extra))
        ordinary = SO.create(vals)
        with self.assertRaisesRegex(UserError, 'created by Create Day SO only'):
            ordinary.write({'dist_is_day_so': True})
        with self.assertRaisesRegex(UserError, 'created by Create Day SO only'):
            self.order.with_user(self.sup).write({'dist_business_day_id': False})
        copy = self.order.with_user(self.sup).copy()
        self.assertEqual((copy.dist_is_day_so, copy.dist_business_day_id.id, copy.state), (False, False, 'draft'))
        copy.order_line[:1].product_uom_qty = 1

    def test_g3_lines_locked(self):
        """SM-06-G3 / BR-43 / FR-SO-08: line edit, creation (explicit and default order), removal, relocation and
        "Update prices" are refused for SUP and ADM; the totals are unchanged."""
        line = self.order.order_line[:1]
        total = self.order.amount_total
        other = self.env['sale.order'].with_user(self.sup).create({'partner_id': self.customer.id, 'warehouse_id': self.wh1.id})
        for user in (self.sup, self.adm):
            l = line.with_user(user)
            attempts = (
                lambda: l.write({'product_uom_qty': 5}), lambda: l.write({'price_unit': 1.0}), lambda: l.write({'tax_id': [(5,)]}),
                lambda: l.write({'route_id': False}), lambda: l.write({'discount': 10}), lambda: l.unlink(),
                lambda: l.write({'order_id': other.id}),
                lambda: self.env['sale.order.line'].with_user(user).create({'order_id': self.order.id, 'product_id': self.prod_a.id}),
                lambda: self.env['sale.order.line'].with_user(user).with_context(default_order_id=self.order.id).create(
                    {'product_id': self.prod_a.id}),
                lambda: self.order.with_user(user).action_update_prices(),
            )
            for attempt in attempts:
                with self.assertRaisesRegex(UserError, 'lines of a Day Sales Order are locked'), self.env.cr.savepoint():
                    attempt()
        self.assertEqual(self.order.amount_total, total)

    def test_confirm_roles_and_delivery(self):
        """FR-SO-09 / L-ACT-20: ADM, SUP, ACC confirm; a plain sales user cannot. The delivery uses the Distribution
        Delivery type from the Delivery location (SDD-07)."""
        with self.assertRaises(AccessError):
            self.order.with_user(self.salesman).action_confirm()
        self.order.with_user(self.acc).action_confirm()
        config = self.env['dist.warehouse.config'].search([('warehouse_id', '=', self.wh1.id)])
        picking = self.order.picking_ids
        self.assertEqual((self.order.state, len(picking), picking.picking_type_id, picking.location_id),
                         ('sale', 1, config.delivery_picking_type_id, config.delivery_location_id))

    def test_delivery_guard(self):
        """SM-06-G4 / BR-09 / FR-SO-10: the Day SO delivery waits for the sold transfers (FIXTURE-ONLY sold state,
        because a Cleared day always has its sold transfer done)."""
        self.order.with_user(self.sup).action_confirm()
        sold = self.day._dist_sold_picking()
        self.env.cr.execute("UPDATE stock_picking SET state = 'assigned' WHERE id = %s", [sold.id])
        self.env.invalidate_all()
        with self.assertRaisesRegex(UserError, 'Validate the van transfers first: %s' % sold.name), self.env.cr.savepoint():
            self._deliver(self.order)
        self.env.cr.execute("UPDATE stock_picking SET state = 'done' WHERE id = %s", [sold.id])
        self.env.invalidate_all()
        self._deliver(self.order)
        self.assertEqual(self.order.picking_ids.state, 'done')

    def test_cancel(self):
        """X-13 / SM-06-G2 / SM-02-T10 / FR-SO-11 / SDD-23: SUP cancels a draft Day SO → days Cleared, link cleared;
        the cancelled SO stays for audit (no reset, no deletion); the next press posts the days again. A Sent Day SO
        is cancelled too (DEC-115 D-11); confirmed refused; ACC refused."""
        with self.assertRaises(AccessError):
            self.order.with_user(self.acc).action_cancel()
        self.order.with_user(self.sup).action_cancel()
        self.assertEqual((self.order.state, self.day.state, self.day.sale_order_id.id, self.order.dist_is_day_so),
                         ('cancel', 'cleared', False, True))
        with self.assertRaisesRegex(UserError, 'cannot be reset'):
            self.order.with_user(self.sup).action_draft()
        with self.assertRaisesRegex(UserError, 'cannot be deleted'):
            self.order.with_user(self.adm).unlink()
        self._create_day_so()
        second = self.day.sale_order_id
        self.assertTrue(second and second != self.order)
        second.with_user(self.sup).action_quotation_sent()
        self.assertEqual(second.state, 'sent')
        second.with_user(self.sup).action_cancel()                          # DEC-115 D-11: Sent is cancellable
        self.assertEqual((second.state, self.day.state, self.day.sale_order_id.id), ('cancel', 'cleared', False))
        self._create_day_so()
        third = self.day.sale_order_id
        third.with_user(self.sup).action_confirm()
        with self.assertRaisesRegex(UserError, 'only while it is a draft or sent quotation'):
            third.with_user(self.sup).action_cancel()
        self.assertEqual(self.day.state, 'posted')

    def test_rr04e_scope(self):
        """RR-04e-r/w / TS-09: WH2 users neither read nor write the WH1 Day SO; a WH2 keeper still reads ordinary
        sales orders; ACC reads it."""
        ordinary = self.env['sale.order'].create({'partner_id': self.customer.id, 'warehouse_id': self.wh1.id})
        for user in (self.whk2, self.sup2):
            self.assertFalse(self.env['sale.order'].with_user(user).search([('id', '=', self.order.id)]))
            with self.assertRaises(AccessError):
                self.order.with_user(user).read(['name'])
        self.assertTrue(self.env['sale.order'].with_user(self.whk2).search([('id', '=', ordinary.id)]))
        self.assertTrue(self.env['sale.order'].with_user(self.acc).search([('id', '=', self.order.id)]))
        self.assertTrue(self.env['sale.order.line'].with_user(self.whk).search([('order_id', '=', self.order.id)]))
        self.assertFalse(self.env['sale.order.line'].with_user(self.whk2).search([('order_id', '=', self.order.id)]))

    def test_payment_references_for_accounting_readers(self):
        """X-22 / FR-COL-05 and the owner decision of 2026-11-20: the BD "Payments" button is rendered only for
        CSH, ACC, AUD; SUP, ADM, WHK get no payment read access through it."""
        for user, visible in ((self.csh, True), (self.acc, True), (self.aud, True), (self.sup, False), (self.adm, False), (self.whk, False)):
            arch = self.env['dist.business.day'].with_user(user).get_view(self.env.ref('dist_van_sales.view_dist_business_day_form').id)['arch']
            self.assertEqual('action_open_payments' in arch, visible, user.login)


@tagged('post_install', '-at_install')
class TestOriginalDaySo(Step6Common):

    def test_x22_original_day_so(self):
        """X-22 / FR-COL-05 / M-17: a later-collection payment of a posted day shows the original Day SO."""
        ENABLED.start()
        self.addCleanup(ENABLED.stop)
        inv = self._sale(2)
        col = self._collect(inv, self.price_a)
        self._clear()
        self._create_day_so()
        self.assertEqual((inv.sale_order_id, col.original_sale_order_id), (self.day.sale_order_id,) * 2)
        pay = self._payment('later_collection')
        self.assertEqual(pay.dist_original_sale_order_ids, self.day.sale_order_id)
        pay.with_user(self.csh).action_post()
        self.assertEqual(pay.dist_original_sale_order_ids, self.day.sale_order_id)


@tagged('post_install', '-at_install')
class TestBusinessDayClose(Step6Common):
    """SM-01-T02 G1…G4, FR-BD-04, BR-01, TS-07 (close guards), DEC-106, DEC-107, DEC-110."""

    def setUp(self):
        super().setUp()
        CLOSE.start()
        self.addCleanup(CLOSE.stop)

    def _close(self, user=None):
        return self.bd.with_user(user or self.sup).action_close()

    def test_switch_off_refuses(self):
        """The shipped build refuses close (release gate; the switch is set off explicitly, as the enabled candidate
        runs the same suite)."""
        with patch.object(day_so_service, 'DIST_BD_CLOSE_ENABLED', False):
            with self.assertRaisesRegex(UserError, 'not enabled yet'):
                self._close()

    def test_roles(self):
        """L-ACT-02 / FR-SEC-02: CSH, WHK, ACC cannot close."""
        for user in (self.csh, self.whk, self.acc):
            with self.assertRaises(AccessError):
                self._close(user)

    def test_each_blocker_named_then_close(self):
        """G1 (Cleared day), G3 (draft Day SO, open delivery), G4 (synced collection) each block and are named;
        a registered or cancelled collection does not; with everything clear the BD closes and becomes read-only
        (FR-BD-05)."""
        ENABLED.start()
        self.addCleanup(ENABLED.stop)
        inv = self._sale(3)
        col1 = self._collect(inv, self.price_a)
        col2 = self._collect(inv, self.price_a)
        self._clear()
        with self.assertRaisesRegex(UserError, 'Distributor-day %s is Cleared, not posted' % self.day.name):
            self._close()
        self._create_day_so()
        order = self.day.sale_order_id
        with self.assertRaisesRegex(UserError, 'Day Sales Order %s is not confirmed' % order.name):
            self._close()
        order.with_user(self.sup).action_confirm()
        with self.assertRaisesRegex(UserError, 'Delivery %s of %s is not done' % (order.picking_ids.name, order.name)):
            self._close()
        self._deliver(order)
        with self.assertRaisesRegex(UserError, 'Collection %s of .* is not registered' % col1.name):
            self._close()
        self.env['dist.collection.cancel.wizard'].with_user(self.sup).create(
            {'collection_id': col2.id, 'reason_id': self.cancel_reason.id}).action_confirm()
        pay = self._payment('later_collection')
        pay.with_user(self.csh).action_post()
        self.assertEqual((col1.state, col2.state), ('registered', 'cancelled'))
        self._close()
        self.assertEqual((self.bd.state, self.bd.closed_by_id, bool(self.bd.closed_on)), ('closed', self.sup, True))
        with self.assertRaisesRegex(UserError, 'is closed; use a correction document'):
            pay.with_user(self.csh).action_draft()
        with self.assertRaisesRegex(UserError, 'read-only'):
            self.bd.with_user(self.adm).write({'opened_on': self.bd.opened_on})

    def _last_sale_cancelled_day(self):
        """Full workflow: one sale, Start closing (sold transfer with demand 1), W-04 cancels that last sale, so the
        sold transfer is emptied and cancelled; Stock done → Cleared; Create Day SO → Posted without a Day SO."""
        inv = self._sale(1)
        self.day.with_user(self.whk).action_start_closing()
        sold = self.day._dist_sold_picking()
        self.assertEqual((sold.state, sum(sold.move_ids.mapped('product_uom_qty'))), ('assigned', 1.0))
        self._cancel(inv)
        self.assertEqual((sold.state, inv.state), ('cancel', 'cancelled'))
        self.assertFalse(self.day._dist_sold_picking())
        self.day.with_user(self.whk).action_stock_done()
        self.assertEqual(self.day.state, 'cleared')
        self._create_day_so()
        self.assertEqual((self.day.state, self.day.sale_order_id.id), ('posted', False))
        return sold

    def test_last_sale_cancelled_reaches_posted(self):
        """DEC-111 (D-10 / Q-S6-08): the day reaches Posted after W-04 emptied and cancelled its sold transfer, and the
        BD closes, because no sale demand remains."""
        sold = self._last_sale_cancelled_day()
        self._close()
        self.assertEqual((self.bd.state, sold.state), ('closed', 'cancel'))

    def test_sold_with_outstanding_demand_blocks(self):
        """DEC-111 stays narrow: a sold transfer with outstanding demand blocks close whether it is open or cancelled
        (FIXTURE-ONLY states: a posted day always has its sold transfer done)."""
        self._sale(1)
        self._clear()
        self._create_day_so()
        order = self.day.sale_order_id
        order.with_user(self.sup).action_confirm()
        self._deliver(order)
        sold = self.env['stock.picking'].search([('dist_distributor_day_id', '=', self.day.id), ('dist_transfer_kind', '=', 'sold')])
        for state in ('assigned', 'cancel'):
            self.env.cr.execute('UPDATE stock_picking SET state = %s WHERE id = %s', [state, sold.id])
            self.env.invalidate_all()
            with self.assertRaisesRegex(UserError, 'Van transfer %s is %s; it must be done' % (sold.name, state)),                     self.env.cr.savepoint():
                self._close()
        self.env.cr.execute("UPDATE stock_picking SET state = 'done' WHERE id = %s", [sold.id])
        self.env.invalidate_all()
        self._close()
        self.assertEqual(self.bd.state, 'closed')

    def test_cancelled_day_so_does_not_block(self):
        """DEC-106: a cancelled Day SO stays linked to the BD and does not block; its days are posted again by a
        new Day SO, which must be confirmed and delivered."""
        self._sale(1)
        self._clear()
        self._create_day_so()
        cancelled = self.day.sale_order_id
        cancelled.with_user(self.sup).action_cancel()
        with self.assertRaisesRegex(UserError, 'not posted'):
            self._close()
        self._create_day_so()
        order = self.day.sale_order_id
        order.with_user(self.sup).action_confirm()
        self._deliver(order)
        self._close()
        self.assertEqual((self.bd.state, cancelled.state, cancelled.dist_business_day_id), ('closed', 'cancel', self.bd))

    def test_hidden_blockers_counted(self):
        """FR-BD-04 / SE-07: a WH2 blocker (a day not posted and an unregistered collection) is counted, not
        named, for a supervisor of WH1; ADM sees its details."""
        self._clear()
        self._create_day_so()
        day2, inv2 = self._day2()
        col = self._collect(inv2, self.price_a, day=day2)
        with self.assertRaises(UserError) as err:
            self._close(self.sup)
        message = str(err.exception)
        self.assertIn('2 further blockers are in warehouses you cannot access', message)
        for secret in (day2.name, col.name, self.d2.display_name):
            self.assertNotIn(secret, message)
        with self.assertRaisesRegex(UserError, 'Collection %s' % col.name):
            self._close(self.adm)
        self.assertEqual(self.bd.state, 'open')
