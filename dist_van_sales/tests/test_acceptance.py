"""Part 14 acceptance scenarios run end to end in the backend with real roles (Step 11, backend part).

TS-01 (SRC-002 happy path) and TS-02 (partial payment, retailer credit, later collection) follow the SRS numbers on
fixture FX-1. The phone's sales and collections enter through the module's synchronisation service
(``_dist_create_from_sync``) because the mobile API is not built (ISSUE-01): those calls are the only FIXTURE-ONLY
steps. Payment posting and Business Day close are switched on inside the test (release candidates); the shipped build
keeps them off. The remaining scenarios are covered by the step tests listed in
``IMPLEMENTATION/design/acceptance_matrix.md``.
"""
from unittest.mock import patch

from odoo import fields
from odoo.addons.dist_van_sales.models import account_payment as payment_module
from odoo.addons.dist_van_sales.models import day_so_service
from odoo.addons.dist_van_sales.models.dist_pre_invoice import DistSyncError
from odoo.tests import tagged

from .common import DistOpsCommon


@tagged('post_install', '-at_install')
class TestAcceptanceScenarios(DistOpsCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        # FX-1: prices 100 / 150 (VAT-included through the price-included sale tax SET-G-06)
        cls.prod1, cls.prod2 = cls.prod_a, cls.prod_b
        env['product.pricelist.item'].create([
            {'pricelist_id': cls.pl1.id, 'applied_on': '0_product_variant', 'product_id': cls.prod1.id, 'fixed_price': 100},
            {'pricelist_id': cls.pl1.id, 'applied_on': '0_product_variant', 'product_id': cls.prod2.id, 'fixed_price': 150}])
        cls.journal = env['account.journal'].create({'name': 'TS cash', 'type': 'cash', 'code': 'TSCH', 'company_id': cls.c1.id})
        cls.c1.dist_cash_journal_id = cls.journal
        cls.t1 = env['dist.load.template'].create({'name': 'T1', 'line_ids': [
            (0, 0, {'product_id': cls.prod1.id, 'quantity': 200}), (0, 0, {'product_id': cls.prod2.id, 'quantity': 200})]})
        # V1 for dist1 (d1) and V2 for dist2 (d3) in WH1; the Step-3 fixture's 4 units in V1 are removed
        Quant = env['stock.quant']
        Quant._update_available_quantity(cls.prod1, cls.v1.location_id, -4)
        cls.v1.default_template_id = cls.t1
        cls.dist1, cls.dist2 = cls.d1, cls.d3
        cls.vb = env['dist.vehicle'].with_user(cls.adm).create({'name': 'Van TS2', 'plate_number': 'TS-002',
                                                                  'home_warehouse_id': cls.wh1.id, 'default_template_id': cls.t1.id})
        cls.vb.sudo()._dist_system().write({'distributor_id': cls.dist2.id})          # FIXTURE-ONLY (initial assignment)
        env['dist.assignment.history'].with_user(cls.adm)._dist_record_assignment(cls.dist2, 'vehicle', vehicle=cls.vb,
                                                                                 handover_mode='zero_stock')
        for product in (cls.prod1, cls.prod2):
            Quant._update_available_quantity(product, cls.wh1.lot_stock_id, 1000)
        Retailer = env['dist.retailer'].with_user(cls.sup)
        cls.rc = [Retailer.create({'name': 'rc%s' % n, 'shop_name': 'Shop rc%s' % n, 'phone': '09550000%s' % n,
                                   'region_id': cls.r1.id}) for n in range(1, 5)]
        cls.shortage = env['dist.cash.reason'].create({'name': 'Shortage', 'code': 'TSSHORT'})
        cls.n = 0

    def setUp(self):
        super().setUp()
        for patcher in (patch.object(payment_module, 'DIST_PAYMENT_POSTING_ENABLED', True),
                        patch.object(day_so_service, 'DIST_BD_CLOSE_ENABLED', True)):
            patcher.start()
            self.addCleanup(patcher.stop)

    # ------------------------------------------------------------------ helpers (each step as its role)
    def _load(self, vehicle, bd=None):
        """FR-LD-01…06: WHK top-up with T1 and validation of the load transfer; returns the distributor-day."""
        Wizard = self.env['dist.topup.wizard'].with_user(self.whk).with_context(default_vehicle_id=vehicle.id)
        wiz = Wizard.create({'vehicle_id': vehicle.id, 'business_day_id': (bd or self.bd).id, 'template_id': self.t1.id})
        wiz._onchange_template_id()
        picking = self.env['stock.picking'].browse(wiz.action_confirm()['res_id'])
        self._validate(picking)
        return picking.dist_distributor_day_id

    def _validate(self, picking, user=None):
        p = picking.with_user(user or self.whk)
        if p.state == 'draft':
            p.action_confirm()
        p.action_assign()
        for move in p.move_ids:
            move.quantity = move.product_uom_qty
        p.move_ids.picked = True
        p.button_validate()

    def _sell(self, day, retailer, q1, q2, paid):
        """App sale (FIXTURE-ONLY caller of the sync service, ISSUE-01)."""
        type(self).n += 1
        lines = [{'product_id': p.id, 'qty_entered': q, 'price_unit_base': price}
                 for p, q, price in ((self.prod1, q1, 100), (self.prod2, q2, 150)) if q]
        return self.env['dist.pre.invoice']._dist_create_from_sync(day, {
            'client_uuid': 'ts-%s-%s' % (self.id(), self.n), 'retailer_id': retailer.id,
            'date_sale': fields.Datetime.now(), 'amount_paid_at_sale': paid, 'lines': lines})

    def _collect(self, day, invoice, amount):
        type(self).n += 1
        return self.env['dist.collection']._dist_create_from_sync(day, {
            'client_uuid': 'tsc-%s-%s' % (self.id(), self.n), 'pre_invoice_id': invoice.id, 'amount': amount,
            'date_collected': fields.Datetime.now()})

    def _close_stock(self, day):
        day.with_user(self.whk).action_start_closing()
        self._validate(day._dist_sold_picking())
        day.with_user(self.whk).action_stock_done()

    def _handover(self, day, amount):
        context = day.with_user(self.csh).action_register_handover()['context']
        Payment = self.env['account.payment'].with_user(self.csh).with_context(**context)
        pay = Payment.create(dict(Payment.default_get(['journal_id']), amount=amount))
        pay.action_post()
        return pay

    def _sold_quantities(self, day):
        return {m.product_id: m.product_uom_qty for m in day._dist_sold_picking().move_ids}

    # ------------------------------------------------------------------ TS-01
    def test_ts01_happy_path(self):
        """INT-ODOO-10 / TS-01 rows 1–11 (SRC-002): load, sell, close, cash, Day SO, delivery, invoice and reconcile,
        close the BD, RPT-01 difference 0."""
        day1, day2 = self._load(self.v1), self._load(self.vb)                                          # 2
        self.assertEqual({q.product_id: q.quantity for q in self.env['stock.quant'].search(
            [('location_id', '=', self.v1.location_id.id)])}, {self.prod1: 200.0, self.prod2: 200.0})
        rc1, rc2, rc3, rc4 = self.rc
        invs = [self._sell(day1, rc1, 50, 75, 16250), self._sell(day1, rc2, 60, 70, 16500),          # 3
                self._sell(day2, rc3, 40, 30, 8500), self._sell(day2, rc4, 50, 50, 12500)]
        self.assertEqual([i.amount_total for i in invs], [16250, 16500, 8500, 12500])
        self.assertEqual({i.state for i in invs}, {'synced'})
        for day in (day1, day2):                                                                     # 4
            day.with_user(self.whk).action_start_closing()
        self.assertEqual(self._sold_quantities(day1), {self.prod1: 110, self.prod2: 145})
        self.assertEqual(self._sold_quantities(day2), {self.prod1: 90, self.prod2: 80})
        for day in (day1, day2):                                                                     # 5
            self._validate(day._dist_sold_picking())
            day.with_user(self.whk).action_stock_done()
        self.assertEqual({l.product_id: l.kept_qty for l in day1.line_ids}, {self.prod1: 90, self.prod2: 55})
        self.assertEqual({l.product_id: l.kept_qty for l in day2.line_ids}, {self.prod1: 110, self.prod2: 120})
        pay1, pay2 = self._handover(day1, 32750), self._handover(day2, 21000)                          # 6
        self.assertEqual({i.state for i in invs}, {'registered'})
        self.assertEqual((day1.state, day2.state), ('cleared', 'cleared'))
        self.bd.with_user(self.sup).action_create_day_so()                                           # 7
        order = day1.sale_order_id
        self.assertEqual((day2.sale_order_id, order.state, order.warehouse_id, order.partner_id), (order, 'draft', self.wh1, self.customer))
        self.assertEqual(sorted((l.product_id.id, l.product_uom_qty, l.price_unit) for l in order.order_line),
                         sorted([(self.prod1.id, 200.0, 100.0), (self.prod2.id, 225.0, 150.0)]))
        self.assertEqual(order.amount_total, 53750)
        self.assertEqual((day1.state, day2.state), ('posted', 'posted'))
        order.with_user(self.acc).action_confirm()                                                   # 8
        delivery = order.picking_ids
        config = self.env['dist.warehouse.config'].search([('warehouse_id', '=', self.wh1.id)])
        self.assertEqual((delivery.picking_type_id, delivery.location_id), (config.delivery_picking_type_id, config.delivery_location_id))
        self._validate(delivery)
        self.assertEqual(delivery.state, 'done')
        invoice = order.with_user(self.acc)._create_invoices()                                        # 9
        invoice.with_user(self.acc).action_post()
        self.assertEqual(invoice.amount_total, 53750)
        receivable = invoice.line_ids.filtered(lambda l: l.account_id.account_type == 'asset_receivable')
        payment_lines = (pay1 | pay2).move_id.line_ids.filtered(lambda l: l.account_id == receivable.account_id)
        (receivable | payment_lines).with_user(self.acc).reconcile()
        self.assertIn(invoice.payment_state, ('paid', 'in_payment'))
        self.bd.with_user(self.sup).action_close()                                                   # 10
        self.assertEqual(self.bd.state, 'closed')
        rows = self.env['dist.report.daily.stock'].search([('business_day_id', '=', self.bd.id)])     # 11
        self.assertEqual(len(rows), 4)
        self.assertEqual(set(rows.mapped('difference_qty')), {0.0})
        self.assertEqual({(r.distributor_id, r.product_id): r.distributed_qty for r in rows},
                         {(self.dist1, self.prod1): 110, (self.dist1, self.prod2): 145,
                          (self.dist2, self.prod1): 90, (self.dist2, self.prod2): 80})
        self.assertEqual((day1.amount_expected, day1.amount_unexplained, day2.amount_unexplained), (32750, 0, 0))

    # ------------------------------------------------------------------ TS-12
    def test_ts12_corrections_after_close(self):
        """TS-12 / FR-COR-01 … 05 (DEC-115 D-16b): after TS-01's BD is really closed and BD2 is open, ACC records a
        credit note correction for 1,000: a draft reversal of the Day SO invoice with dist_correction_of_day_id = BD1
        and dist_business_day_id = BD2; BD1 "Corrections" lists it; BD1 values are unchanged."""
        self.test_ts01_happy_path()
        bd1, order = self.bd, self.bd.sale_order_ids
        invoice = order.invoice_ids
        days = bd1.distributor_day_ids
        before = (bd1.state, bd1.closed_on, tuple(days.mapped('state')), tuple(days.mapped('amount_expected')),
                  order.amount_total, invoice.amount_total, invoice.payment_state,
                  tuple(self.env['account.payment'].search([('dist_business_day_id', '=', bd1.id)]).mapped('state')))
        self.env.cr.execute('UPDATE dist_business_day SET date = date - 1 WHERE id = %s', [bd1.id])    # FIXTURE-ONLY
        bd1.invalidate_recordset()
        bd2 = self.env['dist.business.day'].browse(self.env['dist.business.day'].with_user(self.sup).action_open_today()['res_id'])
        action = bd1.with_user(self.acc).action_record_correction()
        wizard = self.env['dist.correction.wizard'].with_user(self.acc).browse(action['res_id'])
        self.assertEqual(wizard.hosting_day_id, bd2)
        wizard.write({'correction_type': 'credit_note', 'invoice_id': invoice.id, 'reason': 'returned goods'})
        credit = self.env['account.move'].browse(wizard.action_confirm()['res_id'])
        self.assertEqual((credit.move_type, credit.state, credit.reversed_entry_id, credit.dist_correction_of_day_id,
                          credit.dist_business_day_id), ('out_refund', 'draft', invoice, bd1, bd2))
        line1, line2 = credit.invoice_line_ids.sorted(lambda l: l.product_id.id)[:2]
        credit.with_user(self.acc).write({'invoice_line_ids': [(1, line1.id, {'quantity': 10}), (2, line2.id)]})
        self.assertEqual(credit.amount_total, 1000)
        self.assertEqual(bd1.with_user(self.acc).correction_account_move_ids, credit)
        self.assertEqual(bd1.with_user(self.acc).action_open_corrections()['res_id'], bd1.id)
        bd1.invalidate_recordset()
        self.assertEqual((bd1.state, bd1.closed_on, tuple(days.mapped('state')), tuple(days.mapped('amount_expected')),
                          order.amount_total, invoice.amount_total, invoice.payment_state,
                          tuple(self.env['account.payment'].search([('dist_business_day_id', '=', bd1.id)]).mapped('state'))),
                         before)
        with self.assertRaises(ValueError):                                     # SUP is not offered the credit note
            self.env['dist.correction.wizard'].with_user(self.sup).create(
                {'correction_of_day_id': bd1.id, 'correction_type': 'credit_note', 'invoice_id': invoice.id})

    # ------------------------------------------------------------------ TS-02
    def test_ts02_partial_payment_credit_and_later_collection(self):
        """BR-15 / TS-02 rows 1–7: retailer credit, a cash shortage approved, a later collection in BD2 registered on
        its own payment that shows the original Day SO of BD1; an amount above the due is rejected."""
        day = self._load(self.v1)
        rc1, rc2 = self.rc[0], self.rc[1]
        sale1 = self._sell(day, rc1, 100, 0, 4000)                                                     # 1
        self._sell(day, rc2, 50, 0, 5000)
        self.assertEqual((day.amount_expected, day.amount_paid_at_sale, day.amount_retailer_credit), (15000, 9000, 6000))
        self._close_stock(day)                                                                       # 2/3 variant
        self._handover(day, 8500)
        self.assertEqual((day.amount_unexplained, day.state), (500, 'pending'))
        activity_type = self.env.ref('dist_van_sales.mail_act_dist_cash_difference')
        self.assertTrue(self.env['mail.activity'].search([('res_model', '=', 'dist.distributor.day'), ('res_id', '=', day.id),
                                                          ('activity_type_id', '=', activity_type.id), ('user_id', '=', self.sup.id)]))
        wizard = self.env['dist.cash.approve.wizard'].with_user(self.sup).with_context(
            **day.with_user(self.sup).action_approve_cash()['context']).create({'reason_id': self.shortage.id})  # 4
        wizard.action_confirm()
        self.assertEqual(day.state, 'cleared')
        self.bd.with_user(self.sup).action_create_day_so()
        bd1_order = day.sale_order_id
        self.assertTrue(bd1_order)
        # BD2 (FIXTURE-ONLY: BD1 moved to yesterday so that today's BD can open)
        self.env.cr.execute('UPDATE dist_business_day SET date = date - 1 WHERE id = %s', [self.bd.id])
        self.env.invalidate_all()
        bd2 = self.env['dist.business.day'].browse(self.env['dist.business.day'].with_user(self.sup).action_open_today()['res_id'])
        day_bd2 = self._load(self.v1, bd=bd2)
        with self.assertRaises(DistSyncError) as err:                                                # 7
            self._collect(day_bd2, sale1, 7000)
        self.assertEqual(err.exception.code, 'COLLECTION_EXCEEDS_DUE')
        unexplained_before = day_bd2.amount_unexplained
        col = self._collect(day_bd2, sale1, 6000)                                                     # 5
        self.assertEqual((sale1.amount_due, sale1.payment_state, day_bd2.amount_unexplained), (0, 'paid', unexplained_before))
        day_bd2.with_user(self.whk).action_start_closing()                                           # 6
        context = day_bd2.with_user(self.csh).action_register_collections()['context']
        Payment = self.env['account.payment'].with_user(self.csh).with_context(**context)
        pay = Payment.create(Payment.default_get(['journal_id', 'amount', 'dist_collection_ids']))
        self.assertEqual((pay.amount, pay.dist_collection_ids), (6000, col))
        pay.action_post()
        self.assertEqual((col.state, col.payment_id, pay.dist_original_sale_order_ids), ('registered', pay, bd1_order))
