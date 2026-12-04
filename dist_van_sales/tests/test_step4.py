from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from odoo.addons.dist_van_sales.models.dist_pre_invoice import DistSyncError
from .common import DistOpsCommon


class Step4Common(DistOpsCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.cancel_reason = env['dist.cancel.reason'].create({'name': 'Retailer refused', 'code': 'REFUSED'})
        cls.old_reason = env['dist.cancel.reason'].create({'name': 'Old', 'code': 'OLD', 'active': False})
        cls.price_a = cls.c1.dist_pricelist_id._get_product_price(cls.prod_a, 1.0)
        cls.day = env['dist.distributor.day'].with_user(cls.sup).create({'business_day_id': cls.bd.id, 'distributor_id': cls.d1.id})
        cls.n = 0

    def _sale(self, qty, day=None, retailer=None, paid=0.0, price=None):
        type(self).n += 1
        return self.env['dist.pre.invoice']._dist_create_from_sync(day or self.day, {
            'client_uuid': 'uuid-%s-%s' % (self.id(), self.n), 'retailer_id': (retailer or self.rt1).id,
            'date_sale': fields.Datetime.now(), 'amount_paid_at_sale': paid,
            'lines': [{'product_id': self.prod_a.id, 'qty_entered': qty, 'price_unit_base': self.price_a if price is None else price}]})

    def _collect(self, invoice, amount, day=None):
        type(self).n += 1
        return self.env['dist.collection']._dist_create_from_sync(day or self.day, {
            'client_uuid': 'col-%s-%s' % (self.id(), self.n), 'pre_invoice_id': invoice.id, 'amount': amount,
            'date_collected': fields.Datetime.now()})

    def _cancel(self, invoice, user=None, reason=None):
        wiz = self.env['dist.pre.invoice.cancel.wizard'].with_user(user or self.sup).create(
            {'pre_invoice_id': invoice.id, 'reason_id': (reason or self.cancel_reason).id})
        return wiz.action_confirm()

    def _validate(self, picking, user=None):
        p = picking.with_user(user or self.whk)
        if p.state == 'draft':
            p.action_confirm()
        p.action_assign()
        for move in p.move_ids:
            move.quantity = move.product_uom_qty
        p.move_ids.picked = True
        p.button_validate()

    def _available(self):
        self.v1.invalidate_recordset()
        return self.v1._dist_available_for_sale().get(self.prod_a, 0.0)

    def _on_hand(self):
        return self.v1._dist_van_quantities().get(self.prod_a, 0.0)

    def _sold(self, day=None):
        return (day or self.day)._dist_sold_picking()


@tagged('post_install', '-at_install')
class TestPreInvoiceService(Step4Common):
    """M-15/M-16, SM-03-T01, FR-SAL-01…05, BR-11, INT-API-12 server rules (service staged: ISSUE-01)."""

    def test_create_and_amounts(self):
        """FR-SAL-03."""
        inv = self._sale(3, paid=self.price_a)
        self.assertEqual((inv.state, inv.distributor_id, inv.region_id, inv.vehicle_id, inv.warehouse_id),
                         ('synced', self.d1, self.r1, self.v1, self.wh1))
        self.assertTrue(inv.name.startswith('PI/%s/' % self.d1.code))
        self.assertAlmostEqual(inv.amount_total, 3 * self.price_a)
        self.assertAlmostEqual(inv.amount_due, 2 * self.price_a)
        self.assertEqual(inv.payment_state, 'partial')
        self.assertLess(inv.amount_untaxed, inv.amount_total)          # price-included SET-G-06 tax
        self.assertFalse(inv.price_mismatch)
        same = self.env['dist.pre.invoice']._dist_create_from_sync(self.day, {
            'client_uuid': inv.client_uuid, 'retailer_id': self.rt1.id, 'date_sale': fields.Datetime.now(),
            'lines': [{'product_id': self.prod_a.id, 'qty_entered': 1, 'price_unit_base': self.price_a}]})
        self.assertEqual(same, inv)                                    # BR-11 duplicate UUID
        self.assertTrue(self._sale(1, price=self.price_a + 1).price_mismatch)   # FR-SAL-05 flag only

    def test_refusals(self):
        with self.assertRaisesRegex(DistSyncError, 'RETAILER_NOT_ALLOWED'):
            self._sale(1, retailer=self.rt_r2)
        with self.assertRaisesRegex(DistSyncError, 'INSUFFICIENT_VAN_STOCK'):
            self._sale(5)
        with self.assertRaisesRegex(DistSyncError, 'INVALID_PAYMENT'), self.env.cr.savepoint():
            self._sale(1, paid=self.price_a * 2)

    def test_direct_create_and_edit_refused(self):
        """FR-SAL-01 / FR-SAL-02: no backend create for any role (the distributor's CR right is installed but
        every create outside the sync service is refused); read-only; no delete."""
        vals = {'client_uuid': 'x', 'distributor_day_id': self.day.id, 'retailer_id': self.rt1.id, 'region_id': self.r1.id,
                'date_sale': fields.Datetime.now(), 'synced_on': fields.Datetime.now(), 'currency_id': self.c1.currency_id.id,
                'company_id': self.c1.id}
        for user in (self.adm, self.sup, self.d1.user_id):
            with self.assertRaises(UserError, msg=user.login):
                self.env['dist.pre.invoice'].with_user(user).create(vals)
        inv = self._sale(1)
        with self.assertRaises(UserError):
            inv.with_user(self.adm).write({'amount_paid_at_sale': 0})
        with self.assertRaises(UserError):
            inv.line_ids.with_user(self.adm).write({'qty_entered': 9})
        with self.assertRaises(UserError):
            inv.with_user(self.adm).unlink()

    def test_scope(self):
        inv = self._sale(1)
        self.assertEqual(self.env['dist.pre.invoice'].with_user(self.d1.user_id).search([]), inv)   # RR-02b
        self.assertFalse(self.env['dist.pre.invoice'].with_user(self.d2.user_id).search([]))
        self.assertIn(inv, self.env['dist.pre.invoice'].with_user(self.whk).search([]))           # RR-04a WH1
        self.assertIn(inv, self.env['dist.pre.invoice'].with_user(self.aud).search([]))


@tagged('post_install', '-at_install')
class TestAvailabilityAndClosing(Step4Common):
    """RPT-02 formula (assignment 17), SM-02-T02 Start closing, SM-03-T05 cancellation effects,
    SM-02-A2 Reopen stock."""

    def test_rpt02_before_closing(self):
        """FR-SAL-04."""
        self.assertEqual((self._on_hand(), self._available()), (4.0, 4.0))
        inv = self._sale(3)
        self.assertEqual((self._on_hand(), self._available()), (4.0, 1.0))
        self._cancel(inv)                                              # never left the van: available at once
        self.assertEqual((inv.state, inv.cancelled_by_type, self._available()), ('cancelled', 'supervisor', 4.0))

    def test_start_closing(self):
        """FR-DDY-04 / FR-DDY-06 / OOS-18: Guards, sold transfer (created at Start closing, not at close) = Σ non-cancelled pre-invoices, DAY_LOCKED afterwards."""
        self._sale(3)
        self._cancel(self._sale(1))
        for user in (self.csh, self.acc, self.aud):
            with self.assertRaises(AccessError, msg=user.login):
                self.day.with_user(user).action_start_closing()
        picking, _w = self._topup(self.whk)
        with self.assertRaisesRegex(UserError, 'load transfers'):
            self.day.with_user(self.whk).action_start_closing()
        picking.with_user(self.whk).action_cancel()
        self.day.with_user(self.whk).action_start_closing()
        sold = self._sold()
        self.assertEqual((self.day.state, self.day.closing_started_by_id), ('closing', self.whk))
        self.assertEqual((sold.state, sold.location_dest_id, [(m.product_id, m.product_uom_qty) for m in sold.move_ids]),
                         ('assigned', self.cfg1.delivery_location_id, [(self.prod_a, 3.0)]))
        with self.assertRaisesRegex(DistSyncError, 'DAY_LOCKED'):
            self._sale(1)
        self.assertEqual((self._on_hand(), self._available()), (4.0, 1.0))   # not transferred yet
        self._validate(sold)
        self.assertEqual((self._on_hand(), self._available()), (1.0, 1.0))   # moved to Delivery

    def test_start_closing_without_sales_creates_no_transfer(self):
        self.day.with_user(self.sup).action_start_closing()
        self.assertFalse(self._sold())

    def test_cancel_before_sold_done_reduces_demand(self):
        """FR-SAL-07."""
        big, small = self._sale(3), self._sale(1)
        self.day.with_user(self.whk).action_start_closing()
        self._cancel(small)
        self.assertEqual(self._sold().move_ids.product_uom_qty, 3.0)
        self.assertEqual(self._available(), 1.0)
        self._cancel(big)
        self.assertEqual(self.env['stock.picking'].search([('dist_distributor_day_id', '=', self.day.id),
                                                           ('dist_transfer_kind', '=', 'sold')]).state, 'cancel')
        self.assertEqual(self._available(), 4.0)

    def test_cancel_after_sold_done_needs_the_reversal(self):
        """Stock already at Delivery is not sellable after cancellation; it becomes available only
        when the draft sold_reverse is validated back into the van (assignment 17)."""
        inv = self._sale(3)
        self.day.with_user(self.whk).action_start_closing()
        self._validate(self._sold())
        self.day.with_user(self.whk).action_stock_done()
        self.assertTrue(self.day.stock_done)
        self._cancel(inv)
        reverse = self.env['stock.picking'].search([('dist_distributor_day_id', '=', self.day.id),
                                                    ('dist_transfer_kind', '=', 'sold_reverse')])
        self.assertEqual((reverse.state, reverse.location_id, reverse.location_dest_id, reverse.origin,
                          reverse.move_ids.product_uom_qty), ('draft', self.cfg1.delivery_location_id, self.v1.location_id,
                                                              inv.name, 3.0))
        self.assertFalse(self.day.stock_done)                          # SDD-11 reset
        self.assertEqual((self._on_hand(), self._available()), (1.0, 1.0))   # cancellation alone: nothing back
        self._validate(reverse)
        self.assertEqual((self._on_hand(), self._available()), (4.0, 4.0))

    def test_cancel_guards(self):
        """BR-40 / FR-SAL-06."""
        inv = self._sale(2)
        with self.assertRaisesRegex(DistSyncError, 'INVALID_REASON'):
            self.env['dist.pre.invoice.cancel.wizard'].with_user(self.sup).create(
                {'pre_invoice_id': inv.id, 'reason_id': self.old_reason.id}).action_confirm()
        for user in (self.whk, self.csh):
            with self.assertRaises(AccessError, msg=user.login):
                self._cancel(inv, user=user)
        self._collect(inv, self.price_a)
        with self.assertRaisesRegex(UserError, 'collections'):
            self._cancel(inv)
        other = self._sale(1)
        self.day._dist_system().write({'state': 'posted'})  # FIXTURE-ONLY (posting is Step 6)
        with self.assertRaisesRegex(UserError, 'posted'):
            self._cancel(other)

    def test_reopen_stock(self):
        """FR-DDY-08."""
        self.day.with_user(self.whk).action_start_closing()
        with self.assertRaisesRegex(UserError, 'Stock cannot be reopened: Stock done is not set'):
            self.day.with_user(self.whk).action_reopen_stock()
        self.day.with_user(self.whk).action_stock_done()
        with self.assertRaises(AccessError):
            self.day.with_user(self.sup).action_reopen_stock()
        self.day.with_user(self.whk).action_reopen_stock()
        self.assertFalse(self.day.stock_done)
        self.assertEqual(self.day.line_ids.mapped('kept_qty'), [0.0])

    def test_rpt02_in_opening_and_topup(self):
        """FR-DDY-02 / FR-LD-03 use available-for-sale: a second day of the same van (next BD) opens
        with on hand − pending sales of the earlier day."""
        self._sale(3)
        self.assertEqual(self.v1._dist_available_for_sale()[self.prod_a], 1.0)
        wiz = self.env['dist.topup.wizard'].with_user(self.whk).create({'vehicle_id': self.v1.id, 'business_day_id': self.bd.id,
                                                                        'template_id': self.tpl1.id})
        wiz._onchange_template_id()
        self.assertEqual({(l.product_id, l.quantity) for l in wiz.line_ids if l.product_id == self.prod_a}, {(self.prod_a, 9.0)})

    def test_warehouse_change_with_pending_sales(self):
        """Q-S4-06 evidence: sales not yet transferred are still physically in the van, so the
        existing zero-stock guard already refuses a home-warehouse change while they exist."""
        self._sale(3)
        self.day.with_user(self.whk).action_start_closing()
        self.day._dist_system().write({'state': 'pending'})  # FIXTURE-ONLY (Step 5 recompute)
        self.v1.sudo()._dist_system().write({'distributor_id': False})
        with self.assertRaisesRegex(UserError, 'zero stock'):
            self.v1.with_user(self.adm).write({'home_warehouse_id': self.wh2.id})


@tagged('post_install', '-at_install')
class TestCollections(Step4Common):
    """M-17, SM-05-T01/T04, FR-COL-01/02/06 (own pre-invoices only until ISSUE-02)."""

    def test_collection_reduces_due_and_cancel_restores(self):
        """FR-COL-02 / FR-COL-06."""
        inv = self._sale(3)
        col = self._collect(inv, self.price_a)
        self.assertTrue(col.name.startswith('COL/%s/' % self.d1.code))
        self.assertAlmostEqual(inv.amount_due, 2 * self.price_a)
        with self.assertRaisesRegex(DistSyncError, 'COLLECTION_EXCEEDS_DUE'):
            self._collect(inv, 3 * self.price_a)
        for user in (self.whk, self.csh):
            with self.assertRaises(AccessError):
                self.env['dist.collection.cancel.wizard'].with_user(user).create(
                    {'collection_id': col.id, 'reason_id': self.cancel_reason.id}).action_confirm()
        self.env['dist.collection.cancel.wizard'].with_user(self.sup).create(
            {'collection_id': col.id, 'reason_id': self.cancel_reason.id}).action_confirm()
        self.assertEqual(col.state, 'cancelled')
        self.assertAlmostEqual(inv.amount_due, 3 * self.price_a)

    def test_cross_distributor_and_closed_day(self):
        inv = self._sale(1)
        day2 = self.env['dist.distributor.day'].with_user(self.adm).create({'business_day_id': self.bd.id, 'distributor_id': self.d3.id}) \
            if self.d3.vehicle_id else None
        other_day = self.env['dist.distributor.day'].with_user(self.adm).create({'business_day_id': self.bd.id,
                                                                                'distributor_id': self.d2.id})
        with self.assertRaisesRegex(DistSyncError, 'NOT_FOUND'):   # ISSUE-02 pending
            self._collect(inv, self.price_a, day=other_day)
        col = self._collect(inv, self.price_a)
        self.bd._dist_system().write({'state': 'closed'})  # FIXTURE-ONLY
        with self.assertRaisesRegex(UserError, 'closed'):
            self.env['dist.collection.cancel.wizard'].with_user(self.sup).create(
                {'collection_id': col.id, 'reason_id': self.cancel_reason.id}).action_confirm()

    def test_direct_create_refused(self):
        inv = self._sale(1)
        for user in (self.adm, self.d1.user_id):
            with self.assertRaises(UserError, msg=user.login):
                self.env['dist.collection'].with_user(user).create({
                    'client_uuid': 'c', 'distributor_day_id': self.day.id, 'pre_invoice_id': inv.id, 'amount': 1,
                    'currency_id': self.c1.currency_id.id, 'date_collected': fields.Datetime.now(), 'company_id': self.c1.id})
