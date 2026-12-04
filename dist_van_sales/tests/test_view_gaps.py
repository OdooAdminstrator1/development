"""Part 09 view gaps closed in this increment: L-VIEW-01/03/04/05/07/08, FR-BD-06 smart buttons."""
from datetime import timedelta

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import tagged

from odoo.addons.dist_van_sales.models.dist_pre_invoice import DistSyncError
from .test_step4 import Step4Common


@tagged('post_install', '-at_install')
class TestViewGaps(Step4Common):

    def _arch(self, model, xmlid, user, view_type='form'):
        return self.env[model].with_user(user).get_view(self.env.ref(xmlid).id, view_type)['arch']

    def test_business_day_views(self):
        """L-VIEW-01 (days per state), L-VIEW-03 (Open/Closed/Overdue, group by state), FR-BD-06 (Pre-invoices,
        Collections, Transfers open the BD's records)."""
        self._sale(1)
        self.day.with_user(self.whk).action_start_closing()
        self.assertEqual(self.bd.with_user(self.sup).day_state_summary, 'Closing 1')
        search = self._arch('dist.business.day', 'dist_van_sales.view_dist_business_day_search', self.sup, 'search')
        for token in ('name="open"', 'name="closed"', 'name="overdue"', "'group_by': 'state'"):
            self.assertIn(token, search)
        bd = self.bd.with_user(self.sup)
        for method, model, records in (('action_open_pre_invoices', 'dist.pre.invoice', self.day.pre_invoice_ids),
                                       ('action_open_collections', 'dist.collection', self.day.collection_ids),
                                       ('action_open_transfers', 'stock.picking', self.day.picking_ids)):
            action = getattr(bd, method)()
            self.assertEqual(action['res_model'], model)
            self.assertEqual(self.env[model].with_user(self.sup).search(action['domain']), records)
        self.assertIn('day_state_summary', self._arch('dist.business.day', 'dist_van_sales.view_dist_business_day_tree', self.sup, 'tree'))

    def test_distributor_day_views(self):
        """L-VIEW-04 columns, L-VIEW-05 statusbar with Pending, Pending banner, smart buttons (Payments only for
        CSH, ACC, AUD), L-VIEW-07 search filters and group-bys."""
        tree = self._arch('dist.distributor.day', 'dist_van_sales.view_dist_distributor_day_tree', self.sup, 'tree')
        for field in ('amount_expected', 'amount_handed', 'amount_unexplained', 'stock_done'):
            self.assertIn('name="%s"' % field, tree)
        form = self._arch('dist.distributor.day', 'dist_van_sales.view_dist_distributor_day_form', self.sup)
        self.assertIn('open,closing,pending,cleared,posted', form)
        self.assertIn('Unexplained difference', form)
        for user, shown in ((self.csh, True), (self.acc, True), (self.aud, True), (self.sup, False), (self.whk, False)):
            arch = self._arch('dist.distributor.day', 'dist_van_sales.view_dist_distributor_day_form', user)
            self.assertEqual('action_open_day_payments' in arch, shown, user.login)
        search = self._arch('dist.distributor.day', 'dist_van_sales.view_dist_distributor_day_search', self.sup, 'search')
        for token in ('name="bd_open"', 'name="pending"', "'group_by': 'business_day_id'", "'group_by': 'warehouse_id'",
                      "'group_by': 'state'"):
            self.assertIn(token, search)
        inv = self._sale(1)
        day = self.day.with_user(self.sup)
        self.assertEqual(self.env['dist.pre.invoice'].with_user(self.sup).search(day.action_open_day_pre_invoices()['domain']), inv)

    def test_pre_invoice_list(self):
        """L-VIEW-08: the list shows the amount paid at sale."""
        self.assertIn('amount_paid_at_sale', self._arch('dist.pre.invoice', 'dist_van_sales.view_dist_pre_invoice_tree', self.sup, 'tree'))


@tagged('post_install', '-at_install')
class TestOverdueCron(Step4Common):

    def test_overdue_activity_once_per_day(self):
        """BR-03 / FR-BD-08 / FR-NTF-04 AC: a BD open 4 days with limit 3 is overdue and the daily action creates one
        "Distribution" activity per supervisor of the company; a second run on the same day creates none; a BD
        within the limit gets none (FIXTURE-ONLY BD date)."""
        BD = self.env['dist.business.day']
        self.c1.dist_max_open_days = 3
        self.assertFalse(BD._dist_cron_overdue_activities())
        self.env.cr.execute('UPDATE dist_business_day SET date = CURRENT_DATE - 3 WHERE id = %s', [self.bd.id])
        self.env.invalidate_all()
        self.assertTrue(self.bd.is_overdue)
        created = BD._dist_cron_overdue_activities()
        supervisors = self.env.ref('dist_van_sales.group_dist_supervisor').users.filtered(
            lambda u: u.active and self.c1 in u.company_ids)
        self.assertEqual(set(created.mapped('user_id')), set(supervisors))
        self.assertIn(self.sup, created.mapped('user_id'))
        self.assertEqual(set(created.mapped('res_id')), {self.bd.id})
        self.assertEqual(created.activity_type_id, self.env.ref('dist_van_sales.mail_act_distribution'))
        self.assertFalse(BD._dist_cron_overdue_activities())                 # once per day
        self.assertTrue(self.env.ref('dist_van_sales.ir_cron_dist_overdue_bd').active)


@tagged('post_install', '-at_install')
class TestMonitoring(Step4Common):

    def test_cards_and_stale(self):
        """FR-MON-01 / FR-MON-02 / FR-MON-03 (parts built without Step 7 data): sales, pre-invoice count, cash
        collected; stale when the distributor's last sync is older than SET-G-04 hours; Van stock link; menu for SUP,
        ADM, AUD only."""
        from datetime import timedelta
        from odoo import fields as f
        inv = self._sale(2, paid=self.price_a)
        self._collect(inv, self.price_a)
        day = self.day.with_user(self.sup)
        self.assertEqual((day.mon_sales_amount, day.mon_pre_invoice_count, day.mon_cash_collected),
                         (inv.amount_total, 1, 2 * self.price_a))
        self.assertFalse(day.mon_stale)                                    # never synced: nothing to compare
        device = self.env['dist.device'].search([('distributor_id', '=', self.d1.id), ('state', '=', 'approved')], limit=1) or             self.env['dist.device'].create({'distributor_id': self.d1.id, 'device_uid': 'mon-1', 'state': 'approved',
                                            'company_id': self.c1.id})
        device.write({'last_sync_on': f.Datetime.now() - timedelta(hours=13), 'unsynced_count': 3})   # FIXTURE-ONLY (API writes it, Step 7)
        self.c1.dist_unsynced_warning_hours = 12
        day.invalidate_recordset()
        self.assertTrue(day.mon_stale)
        self.assertEqual(day.mon_unsynced_count, 3)
        device.last_sync_on = f.Datetime.now()
        day.invalidate_recordset()
        self.d1.invalidate_recordset()
        self.assertFalse(day.mon_stale)
        action = day.action_open_van_stock()
        self.assertEqual((action['res_model'], action['domain']), ('dist.report.van.stock', [('vehicle_id', '=', self.v1.id)]))
        menu = self.env.ref('dist_van_sales.menu_dist_monitoring_live')
        Menu = self.env['ir.ui.menu']
        for user, visible in ((self.sup, True), (self.adm, True), (self.aud, True), (self.whk, False), (self.csh, False), (self.acc, False)):
            self.assertEqual(menu.id in Menu.with_user(user)._visible_menu_ids(), visible, user.login)
        action = self.env.ref('dist_van_sales.action_dist_monitoring')
        self.assertIn(self.day, self.env['dist.distributor.day'].with_user(self.sup).search(eval(action.domain)))


@tagged('post_install', '-at_install')
class TestConfigChangeGuard(Step4Common):

    def test_fr_set_08(self):
        """FR-SET-08 AC: changing SET-W-02 with an Open distributor-day (and a loaded van) is refused; the message
        names both reasons; nothing changes."""
        cfg = self.env['dist.warehouse.config'].search([('warehouse_id', '=', self.wh1.id)])
        other = self.env['stock.location'].create({'name': 'Alt delivery', 'usage': 'internal',
                                                   'location_id': self.wh1.view_location_id.id})
        before = cfg.delivery_location_id
        with self.assertRaisesRegex(UserError, 'distributor-days not posted: .*%s.*vehicles with stock' % self.day.name):
            cfg.with_user(self.adm).write({'delivery_location_id': other.id})
        self.assertEqual(cfg.delivery_location_id, before)
        cfg.with_user(self.adm).write({'delivery_location_id': before.id})     # unchanged value: allowed


@tagged('post_install', '-at_install')
class TestPriceReference(Step4Common):

    def test_int_odoo_06_unit_price_reference(self):
        """INT-ODOO-06 / FR-SAL-05: the reference price is the pricelist price of 1.0 product UoM; a quantity-break
        rule for larger quantities does not flag a sale of 12 units at the unit price."""
        self.env['product.pricelist.item'].create({'pricelist_id': self.c1.dist_pricelist_id.id, 'applied_on': '0_product_variant',
                                                   'product_id': self.prod_a.id, 'min_quantity': 10,
                                                   'fixed_price': self.price_a - 1})
        self.env['stock.quant']._update_available_quantity(self.prod_a, self.v1.location_id, 20)
        inv = self._sale(12)
        self.assertFalse(inv.price_mismatch)
        other = self._sale(1, price=self.price_a + 1)
        self.assertTrue(other.price_mismatch)

    def test_nfr_per_05_one_price_lookup_per_sale(self):
        """NFR-PER-05 / INT-ODOO-06 / FR-SAL-05: the prices of a sale are read in one pricelist call. Each product is
        still priced for 1.0 of its own UoM with the rules in force at the sale date, so the flag is the one a per-line
        lookup gives; an unknown product is still refused (PRODUCT_NOT_ALLOWED)."""
        env = self.env
        pricelist = self.c1.dist_pricelist_id
        dozen = env.ref('uom.product_uom_dozen')
        prod_dz = env['product.product'].create({'name': 'Sold by the dozen', 'type': 'product', 'dist_sold_by_distributors': True,
                                                 'list_price': 30.0, 'uom_id': dozen.id, 'uom_po_id': dozen.id,
                                                 'company_id': self.c1.id})
        sale_date = fields.Datetime.now()
        Item = env['product.pricelist.item']
        Item.create({'pricelist_id': pricelist.id, 'applied_on': '0_product_variant', 'product_id': prod_dz.id,
                     'fixed_price': 24.0, 'date_start': sale_date - timedelta(days=1)})            # in force
        Item.create({'pricelist_id': pricelist.id, 'applied_on': '0_product_variant', 'product_id': self.prod_a.id,
                     'fixed_price': self.price_a + 5, 'date_start': sale_date + timedelta(days=1)})  # not yet
        for product in (self.prod_a, prod_dz):
            env['stock.quant']._update_available_quantity(product, self.v1.location_id, 10)
        per_line = {p.id: pricelist._get_product_price(p, 1.0, uom=p.uom_id, date=sale_date) for p in (self.prod_a, prod_dz)}
        self.assertEqual(per_line, {self.prod_a.id: self.price_a, prod_dz.id: 24.0})

        def sale(lines):
            type(self).n += 1
            return env['dist.pre.invoice']._dist_create_from_sync(self.day, {
                'client_uuid': 'one-lookup-%s' % self.n, 'retailer_id': self.rt1.id, 'date_sale': sale_date,
                'amount_paid_at_sale': 0.0,
                'lines': [{'product_id': pid, 'qty_entered': 1, 'price_unit_base': price} for pid, price in lines]})

        same = sale([(self.prod_a.id, self.price_a), (prod_dz.id, 24.0), (self.prod_a.id, self.price_a)])
        self.assertFalse(same.price_mismatch)
        self.assertEqual(same.amount_total, 2 * self.price_a + 24.0)
        self.assertTrue(sale([(self.prod_a.id, self.price_a), (prod_dz.id, 25.0)]).price_mismatch)
        with self.assertRaisesRegex(DistSyncError, 'PRODUCT_NOT_ALLOWED'):
            sale([(self.prod_a.id, self.price_a), (prod_dz.id + 100000, 1.0)])
