"""Step 8 (Part 10): RPT-01 … RPT-08 report models, views, scope and the RPT-01 PDF."""
from odoo.tests import tagged

from .test_step5 import ENABLED, Step5Common


@tagged('post_install', '-at_install')
class TestReports(Step5Common):

    def _row(self, model, **domain):
        # report models are SQL views read by a new request in the application; the test transaction re-reads them
        # after stock changes, so it starts from a fresh cache as such a request would
        self.env.invalidate_all()
        rows = self.env[model].search([(k, '=', v.id if hasattr(v, 'id') else v) for k, v in domain.items()])
        self.assertEqual(len(rows), 1, (model, domain, rows))
        return rows

    def test_rpt01_stock_equation_and_cash(self):
        """RPT-01 (Part 10 §10.2): opening, distributed, kept and the informational difference per day × product;
        kept and difference stay empty until Stock done; the cash section reads the day."""
        self._sale(3)
        self.day.with_user(self.whk).action_start_closing()
        row = self._row('dist.report.daily.stock', distributor_day_id=self.day, product_id=self.prod_a)
        self.assertEqual((row.opening_qty, row.distributed_qty, row.kept_qty, row.difference_qty), (4.0, 3.0, 0.0, 0.0))
        self.assertFalse(self.day.stock_done)
        self._validate(self._sold(self.day))
        self._stock_done()
        row = self._row('dist.report.daily.stock', distributor_day_id=self.day, product_id=self.prod_a)
        self.assertEqual((row.opening_qty, row.loaded_qty, row.distributed_qty, row.returned_qty, row.damaged_qty,
                          row.count_adjustment_qty, row.kept_qty, row.difference_qty), (4.0, 0.0, 3.0, 0.0, 0.0, 0.0, 1.0, 0.0))
        self.assertEqual((row.business_day_id, row.warehouse_id, row.distributor_id, row.uom_id),
                         (self.bd, self.wh1, self.d1, self.prod_a.uom_id))

    def test_rpt01_kept_empty_before_stock_done(self):
        """RPT-01: before Stock done, Kept and Difference are empty (not zero)."""
        self._sale(1)
        row = self._row('dist.report.daily.stock', distributor_day_id=self.day, product_id=self.prod_a)
        self.env.cr.execute('SELECT kept_qty, difference_qty FROM dist_report_daily_stock WHERE id = %s', [row.id])
        self.assertEqual(self.env.cr.fetchone(), (None, None))

    def test_rpt02_van_stock(self):
        """RPT-02 AC (scaled): after 2 units sold and not closed, on hand 4, sold not transferred 2, available 2, as
        the vehicle's available-for-sale rule."""
        self._sale(2)
        row = self._row('dist.report.van.stock', vehicle_id=self.v1, product_id=self.prod_a)
        self.assertEqual((row.on_hand_qty, row.sold_not_transferred_qty, row.available_qty), (4.0, 2.0, 2.0))
        self.assertEqual(row.available_qty, self.v1._dist_available_for_sale()[self.prod_a])
        self.day.with_user(self.whk).action_start_closing()
        self._validate(self._sold(self.day))
        row = self._row('dist.report.van.stock', vehicle_id=self.v1, product_id=self.prod_a)
        self.assertEqual((row.on_hand_qty, row.sold_not_transferred_qty, row.available_qty), (2.0, 0.0, 2.0))

    def test_rpt03_cash_differences(self):
        """RPT-03 (Part 10 §10.4): a Pending day shows unexplained ≠ 0 and an empty reason; the handover payment
        column is rendered only for accounting readers (owner decision 2026-11-20)."""
        ENABLED.start()
        self.addCleanup(ENABLED.stop)
        self._sale(2, paid=2 * self.price_a)
        self._close_day()
        self._payment(amount=self.price_a).with_user(self.csh).action_post()
        self.assertEqual(self.day.state, 'pending')
        action = self.env.ref('dist_van_sales.action_dist_report_cash')
        rows = self.env['dist.distributor.day'].search(eval(action.domain) + [('state', '=', 'pending')])
        self.assertIn(self.day, rows)
        self.assertTrue(self.day.amount_unexplained and not self.day.cash_reason_id)
        view = self.env.ref('dist_van_sales.view_dist_report_cash_tree')
        for user, shown in ((self.csh, True), (self.acc, True), (self.aud, True), (self.sup, False), (self.adm, False)):
            arch = self.env['dist.distributor.day'].with_user(user).get_view(view.id, 'tree')['arch']
            self.assertEqual('handover_payment_id' in arch, shown, user.login)

    def test_rpt04_aging_bucket(self):
        """RPT-04 AC (SDD-20): a pre-invoice of a Business Day 10 days ago with an amount due appears in bucket 8–15
        (FIXTURE-ONLY BD date)."""
        inv = self._sale(2)
        self.env.cr.execute("UPDATE dist_business_day SET date = CURRENT_DATE - 10 WHERE id = %s", [self.bd.id])
        self.env.invalidate_all()
        row = self._row('dist.report.retailer.aging', pre_invoice_id=inv)
        self.assertEqual((row.age_days, row.bucket, row.amount_due, row.retailer_id), (10, '8_15', inv.amount_due, inv.retailer_id))
        cancelled = self._sale(1)
        self._cancel(cancelled)
        self.assertFalse(self.env['dist.report.retailer.aging'].search([('pre_invoice_id', '=', cancelled.id)]))

    def test_rpt05_sales_by_region(self):
        """RPT-05 AC: the pivot by region equals Σ pre-invoice totals of that region; each pre-invoice counts once;
        cancelled sales are excluded."""
        a = self._sale(1)
        b = self._sale(2, price=self.price_a + 5)
        c = self._sale(1)
        self._cancel(c)
        groups = self.env['dist.report.sales'].read_group([('business_day_id', '=', self.bd.id)],
                                                          ['amount:sum', 'amount_untaxed:sum', 'pre_invoice_count:sum', 'qty_base:sum'],
                                                          ['region_id'])
        self.assertEqual(len(groups), 1)
        g = groups[0]
        cur = self.c1.dist_pricelist_id.currency_id
        self.assertEqual(cur.compare_amounts(g['amount'], a.amount_total + b.amount_total), 0)
        self.assertEqual(cur.compare_amounts(g['amount_untaxed'], a.amount_untaxed + b.amount_untaxed), 0)
        self.assertEqual((g['pre_invoice_count'], g['qty_base'], g['region_id'][0]), (2, 3.0, a.region_id.id))

    def test_rpt06_damaged(self):
        """RPT-06: a validated van scrap appears with its quantity, vehicle, distributor and distribution reasons;
        a draft scrap does not. Its value is the recorded valuation (DEC-115 D-18, TestDamagedValue)."""
        self.day.with_user(self.whk).action_start_closing()
        action = self.day.with_user(self.whk).action_report_damaged()
        scrap = self.env['stock.scrap'].with_user(self.whk).with_context(**action['context']).create(
            {'product_id': self.prod_a.id, 'scrap_qty': 1, 'dist_scrap_reason_ids': [(6, 0, self.reason.ids)]})
        self.assertFalse(self.env['dist.report.damaged'].search([('scrap_id', '=', scrap.id)]))
        scrap.with_user(self.sup).action_validate()
        row = self._row('dist.report.damaged', scrap_id=scrap)
        self.assertEqual((row.qty, row.vehicle_id, row.distributor_id, row.warehouse_id, row.reason_id, row.reason_ids,
                          row.prepared_by_id), (1.0, self.v1, self.d1, self.wh1, self.reason, self.reason, self.whk))
        self.assertEqual(row.value_state, 'recorded')
        day_row = self._row('dist.report.daily.stock', distributor_day_id=self.day, product_id=self.prod_a)
        self.assertEqual(day_row.damaged_qty, 1.0)

    def test_scope_and_menus(self):
        """RPT-07 / Part 10 header / RR-04a equivalence: scoped roles read only their warehouses' rows, unscoped roles
        all; report menus per Part 09."""
        self._sale(1)
        day2 = self.env['dist.distributor.day'].with_user(self.adm).create({'business_day_id': self.bd.id, 'distributor_id': self.d2.id})
        self.env['stock.quant']._update_available_quantity(self.prod_a, self.v2.location_id, 2)
        self._sale(1, day=day2, retailer=self.rt_r2)
        for model in ('dist.report.daily.stock', 'dist.report.van.stock', 'dist.report.retailer.aging', 'dist.report.sales'):
            for user, warehouses in ((self.sup, {self.wh1}), (self.sup2, {self.wh2}), (self.adm, {self.wh1, self.wh2}),
                                     (self.aud, {self.wh1, self.wh2})):
                Report = self.env[model].with_user(user)
                if not Report.check_access_rights('read', raise_exception=False):
                    continue
                self.assertEqual(set(Report.search([]).mapped('warehouse_id')), warehouses, (model, user.login))
        Menu = self.env['ir.ui.menu']
        expect = {
            'menu_dist_report_daily': {self.csh, self.acc, self.aud, self.sup, self.adm, self.whk},
            'menu_dist_report_van_stock': {self.adm, self.sup, self.whk, self.aud},
            'menu_dist_report_cash': {self.adm, self.sup, self.csh, self.acc, self.aud},
            'menu_dist_report_aging': {self.adm, self.sup, self.csh, self.acc, self.aud},
            'menu_dist_report_sales': {self.adm, self.sup, self.acc, self.aud},
            'menu_dist_report_damaged': {self.adm, self.sup, self.whk, self.acc, self.aud},
        }
        for xmlid, users in expect.items():
            menu = self.env.ref('dist_van_sales.%s' % xmlid)
            for user in (self.csh, self.acc, self.aud, self.sup, self.adm, self.whk):
                self.assertEqual(menu.id in Menu.with_user(user)._visible_menu_ids(), user in users, (xmlid, user.login))

    def test_rpt01_pdf(self):
        """RPT-01 PDF: one section per readable warehouse with stock and cash tables; right-to-left for Arabic; a
        WH2 supervisor gets no WH1 section."""
        self._sale(2)
        Report = self.env['ir.actions.report']
        html = Report.with_user(self.sup)._render_qweb_html('dist_van_sales.report_daily_distribution', self.bd.ids)[0].decode()
        self.assertIn(self.wh1.display_name, html)
        self.assertIn(self.d1.display_name, html)
        self.assertIn('dir="ltr"', html)
        self.assertNotIn(self.wh1.display_name, Report.with_user(self.sup2)._render_qweb_html(
            'dist_van_sales.report_daily_distribution', self.bd.ids)[0].decode())
        self.env['res.lang']._activate_lang('ar_001')
        html_ar = Report.with_user(self.sup).with_context(lang='ar_001')._render_qweb_html(
            'dist_van_sales.report_daily_distribution', self.bd.ids)[0].decode()
        self.assertIn('dir="rtl"', html_ar)
