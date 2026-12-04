"""Requirements audit of 2026-11-23: gaps closed in code (M-03, M-13, FR-SET-04 at Start closing, L-MENU-03/04/05,
FR-CSH-02 / L-VIEW-20, L-VIEW-02, X-08) and built behaviour that had no test (L-CST-M-02/03/04/13, BR-05, BR-22,
BR-33 / FLD-01, FR-RET-10, FR-SET-04 callers, Part 09 menu visibility and defaults)."""
import psycopg2

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tools import mute_logger

from ..models.dist_pre_invoice import DistSyncError
from .test_step4 import Step4Common
from .test_step6 import CLOSE, Step6Common


@tagged('post_install', '-at_install')
class TestAuditGaps(Step4Common):

    def _arch(self, model, xmlid, user, view_type='form'):
        return self.env[model].with_user(user).get_view(self.env.ref(xmlid).id, view_type)['arch']

    def _clear_setting(self, field):
        """FIXTURE-ONLY: settings are locked while a Business Day is open (FR-SET-05); clear one in the database."""
        self.env.cr.execute('UPDATE res_company SET %s = NULL WHERE id = %%s' % field, [self.c1.id])
        self.c1.invalidate_recordset()

    # ------------------------------------------------------------------ code gaps
    def test_m03_distributor_days(self):
        """M-03 / FR-DST-05: the distributor lists his distributor-days; the form has the Distributor days page."""
        self.assertIn(self.day, self.d1.with_user(self.sup).distributor_day_ids)
        self.assertIn('name="distributor_days"', self._arch('dist.distributor', 'dist_van_sales.view_dist_distributor_form', self.adm))

    def test_m13_sold_transfer_ids(self):
        """M-13: sold_transfer_ids = the day's sold and sold_reverse transfers."""
        inv = self._sale(2)
        self.assertFalse(self.day.sold_transfer_ids)
        self.day.with_user(self.whk).action_start_closing()
        sold = self.day._dist_sold_picking()
        self.assertEqual(self.day.sold_transfer_ids, sold)
        self._validate(sold)
        self.day.with_user(self.whk).action_stock_done()
        self._cancel(inv)
        self.assertEqual(set(self.day.sold_transfer_ids.mapped('dist_transfer_kind')), {'sold', 'sold_reverse'})
        self.assertNotIn('load', self.day.sold_transfer_ids.mapped('dist_transfer_kind'))

    def test_fr_set_04_callers(self):
        """FR-SET-04: Start closing, Create Day SO and top-up list the missing settings."""
        self._sale(1)
        self._clear_setting('dist_customer_id')
        with self.assertRaisesRegex(UserError, 'Missing setting: Distribution Customer'):
            self.day.with_user(self.whk).action_start_closing()
        self.assertEqual(self.day.state, 'open')
        self._clear_setting('dist_pricelist_id')
        with self.assertRaisesRegex(UserError, 'Missing setting'):
            self.env['dist.topup.wizard'].with_user(self.whk)._dist_check(self.v1, self.bd)

    def test_menu_defaults_and_filters(self):
        """FR-SAL-09 / L-MENU-03 (list, form, kanban; BD open, grouped by BD), L-MENU-04 (BD open), L-MENU-05
        (Synced)."""
        day_action = self.env.ref('dist_van_sales.action_dist_distributor_day')
        self.assertEqual(set(day_action.view_mode.split(',')), {'tree', 'form', 'kanban'})
        self.assertIn("'search_default_bd_open': 1", day_action.context)
        self.assertIn("'search_default_by_bd': 1", day_action.context)
        self.assertIn("'search_default_bd_open': 1", self.env.ref('dist_van_sales.action_dist_pre_invoice').context)
        self.assertIn("'search_default_synced': 1", self.env.ref('dist_van_sales.action_dist_collection').context)
        self.assertIn("'search_default_open'", self.env.ref('dist_van_sales.action_dist_business_day').context)
        self.assertIn('name="bd_open"', self._arch('dist.pre.invoice', 'dist_van_sales.view_dist_pre_invoice_search', self.sup, 'search'))
        search = self._arch('dist.collection', 'dist_van_sales.view_dist_collection_search', self.sup, 'search')
        for token in ('name="synced"', 'name="registered"', 'name="cancelled"', 'name="bd_open"'):
            self.assertIn(token, search)
        kanban = self.env['dist.distributor.day'].with_user(self.sup).get_view(
            self.env.ref('dist_van_sales.view_dist_distributor_day_kanban').id, 'kanban')['arch']
        self.assertIn('distributor_id', kanban)

    def test_menu_visibility(self):
        """Part 09 §9.1: every module menu is visible exactly to the roles of the table (ADM includes SUP)."""
        read = {self.adm, self.sup, self.whk, self.csh, self.acc, self.aud}
        expect = {
            'menu_dist_business_day': read, 'menu_dist_distributor_day': read, 'menu_dist_pre_invoice': read,
            'menu_dist_collection': read, 'menu_dist_day_so': read,
            'menu_dist_open_today': {self.adm, self.sup},
            'menu_dist_payment': {self.csh, self.acc, self.aud},
            'menu_dist_monitoring_live': {self.adm, self.sup, self.aud}, 'menu_dist_map': {self.adm, self.sup, self.aud},
            'menu_dist_retailer': read, 'menu_dist_region': read, 'menu_dist_distributor': read, 'menu_dist_vehicle': read,
            'menu_dist_load_template': {self.adm, self.whk, self.sup, self.aud},
            'menu_dist_device': {self.adm, self.sup, self.aud},
            'menu_dist_assignment_history': {self.adm, self.sup, self.whk, self.aud},
            'menu_dist_settings': {self.adm}, 'menu_dist_warehouse_config': {self.adm},
            'menu_dist_cash_reason': {self.adm}, 'menu_dist_cancel_reason': {self.adm},
        }
        Menu = self.env['ir.ui.menu']
        for xmlid, users in expect.items():
            menu = self.env.ref('dist_van_sales.%s' % xmlid)
            for user in read:
                self.assertEqual(menu.id in Menu.with_user(user)._visible_menu_ids(), user in users, (xmlid, user.login))

    def test_payment_group_for_the_distribution_customer(self):
        """FR-CSH-02 / L-VIEW-20: the Distribution group shows (and its fields are required) for an inbound payment of
        the Distribution Customer even before a kind is chosen; not for other partners."""
        Payment = self.env['account.payment'].with_user(self.acc)
        customer = self.c1.dist_customer_id
        self.assertTrue(customer)
        pay = Payment.new({'partner_id': customer.id, 'payment_type': 'inbound', 'company_id': self.c1.id})
        self.assertTrue(pay.dist_is_dist_customer)
        other = Payment.new({'partner_id': self.env.user.partner_id.id, 'payment_type': 'inbound', 'company_id': self.c1.id})
        self.assertFalse(other.dist_is_dist_customer)
        outbound = Payment.new({'partner_id': customer.id, 'payment_type': 'outbound', 'company_id': self.c1.id})
        self.assertFalse(outbound.dist_is_dist_customer)
        arch = self._arch('account.payment', 'account.view_account_payment_form', self.acc)
        self.assertIn('not dist_payment_kind and not dist_is_dist_customer', arch)
        self.assertIn('required="dist_is_dist_customer"', arch)

    def test_business_day_form_notebook(self):
        """L-VIEW-02: notebook Distributor Days and Day SOs; ribbon Overdue."""
        arch = self._arch('dist.business.day', 'dist_van_sales.view_dist_business_day_form', self.sup)
        for token in ('name="distributor_days"', 'name="day_sos"', 'sale_order_ids', 'Overdue'):
            self.assertIn(token, arch)
        self.assertTrue(self.bd.with_user(self.whk).read(['sale_order_ids']))

    def test_x08_transfer_kinds(self):
        """X-08: exactly load / sold / sold_reverse / return / correction."""
        kinds = {key for key, _label in self.env['stock.picking']._fields['dist_transfer_kind'].selection}
        self.assertEqual(kinds, {'load', 'sold', 'sold_reverse', 'return', 'correction'})

    # ------------------------------------------------------------------ Part 09 views (arch)
    def test_fr_ddy_10_distributor_day_form(self):
        """FR-DDY-10: header buttons per state; stock section (snapshot lines, pickings, scraps); cash section
        (expected, paid at sale, retailer credit, handed, unexplained, approval); pre-invoices; collections."""
        arch = self._arch('dist.distributor.day', 'dist_van_sales.view_dist_distributor_day_form', self.adm)
        for token in ('<header', 'name="stock"', 'name="line_ids"', 'name="picking_ids"', 'name="scrap_ids"',
                      'name="cash"', 'name="amount_expected"', 'name="amount_paid_at_sale"', 'name="amount_retailer_credit"',
                      'name="amount_handed"', 'name="amount_unexplained"', 'name="cash_approved_by_id"',
                      'name="pre_invoices"', 'name="pre_invoice_ids"', 'name="collections"', 'name="collection_ids"'):
            self.assertIn(token, arch)

    def test_l_view_10_collection_views(self):
        """L-VIEW-10: list/form show name, date, distributor, retailer, original pre-invoice, amount, state, payment
        (payment only for the accounting roles); Cancel (W-08) for SUP/ADM while synced."""
        for xmlid, kind in (('view_dist_collection_tree', 'tree'), ('view_dist_collection_form', 'form')):
            arch = self._arch('dist.collection', 'dist_van_sales.' + xmlid, self.acc, kind)
            for field in ('name', 'date_collected', 'distributor_id', 'retailer_id', 'pre_invoice_id', 'amount', 'state',
                          'payment_id'):
                self.assertIn('name="%s"' % field, arch, (xmlid, field))
            self.assertNotIn('name="payment_id"', self._arch('dist.collection', 'dist_van_sales.' + xmlid, self.sup, kind))
        self.assertIn('action_open_cancel', self._arch('dist.collection', 'dist_van_sales.view_dist_collection_form', self.sup))
        self.assertNotIn('action_open_cancel', self._arch('dist.collection', 'dist_van_sales.view_dist_collection_form', self.whk))

    def test_l_view_15_vehicle_form(self):
        """L-VIEW-15: Top-up (WHK), Reassign (ADM), location read-only, templates, van stock smart button."""
        arch = self._arch('dist.vehicle', 'dist_van_sales.view_dist_vehicle_form', self.adm)
        for token in ('action_topup', 'action_open_reassign', 'name="location_id"', 'name="default_template_id"',
                      'name="alt_template_ids"', 'action_open_van_stock'):
            self.assertIn(token, arch)
        self.assertTrue(self.env['dist.vehicle']._fields['location_id'].readonly)
        self.assertNotIn('action_open_reassign', self._arch('dist.vehicle', 'dist_van_sales.view_dist_vehicle_form', self.whk))
        self.assertNotIn('action_topup', self._arch('dist.vehicle', 'dist_van_sales.view_dist_vehicle_form', self.sup))

    def test_l_view_21_picking_form(self):
        """L-VIEW-21: transfer kind, distributor-day and Business Day on the picking form, read-only, visible when
        set, including the correction link X-09 (W-06, DEC-115)."""
        arch = self._arch('stock.picking', 'stock.view_picking_form', self.whk)
        Picking = self.env['stock.picking']
        for field in ('dist_transfer_kind', 'dist_distributor_day_id', 'dist_business_day_id', 'dist_correction_of_day_id'):
            self.assertIn('name="%s" invisible="not %s"' % (field, field), arch)
            self.assertTrue(Picking._fields[field].readonly, field)

    def test_l_view_23_product_flag(self):
        """L-VIEW-23: "Sold by distributors" in the Sales tab of the product form."""
        arch = self.env['product.template'].get_view(self.env.ref('product.product_template_form_view').id, 'form')['arch']
        sale_group = arch[arch.index('name="sale"'):]
        self.assertIn('name="dist_sold_by_distributors"', sale_group)

    def test_l_view_24_user_form(self):
        """L-VIEW-24: "Allowed distribution warehouses" in a Distribution page for ADM; hidden from others."""
        arch = self.env['res.users'].with_user(self.adm).get_view(self.env.ref('base.view_users_form').id, 'form')['arch']
        self.assertIn('name="dist_allowed_warehouse_ids"', arch)
        view = self.env.ref('dist_van_sales.view_users_form_dist')
        self.assertIn('group_dist_admin', view.arch_db)

    # ------------------------------------------------------------------ built, now tested
    def test_db_unique_constraints(self):
        """L-CST-M-02 (retailer ref per company, client UUID), L-CST-M-03 (one distributor per user, code per company),
        L-CST-M-04 (one vehicle per distributor), L-CST-M-13 (one distributor-day per distributor and BD), hit in the
        database."""
        day2 = self.env['dist.distributor.day'].with_user(self.adm).create({'business_day_id': self.bd.id, 'distributor_id': self.d2.id})
        self.env.flush_all()
        statements = [
            ('UPDATE dist_retailer SET ref = (SELECT ref FROM dist_retailer WHERE id = %s) WHERE id = %s', [self.rt1.id, self.rt_r2.id]),
            ("UPDATE dist_retailer SET client_uuid = 'dup-uuid' WHERE id IN %s", [(self.rt1.id, self.rt_r2.id)]),
            ('UPDATE dist_distributor SET user_id = %s WHERE id = %s', [self.d1.user_id.id, self.d2.id]),
            ('UPDATE dist_distributor SET code = (SELECT code FROM dist_distributor WHERE id = %s) WHERE id = %s', [self.d1.id, self.d2.id]),
            ('UPDATE dist_vehicle SET distributor_id = %s WHERE id = %s', [self.d1.id, self.v2.id]),
            ('UPDATE dist_distributor_day SET distributor_id = %s WHERE id = %s', [self.d1.id, day2.id]),
        ]
        for sql, params in statements:
            with self.subTest(sql=sql[:60]), mute_logger('odoo.sql_db'):
                with self.assertRaises(psycopg2.IntegrityError) as err, self.env.cr.savepoint():
                    self.env.cr.execute(sql, params)
                self.assertEqual(err.exception.pgcode, '23505')

    def test_br05_closed_business_day_read_only(self):
        """BR-05: a closed Business Day cannot be written, not even by a Distribution Admin."""
        self.bd._dist_system().write({'state': 'closed'})       # FIXTURE-ONLY (close ships off)
        for user in (self.sup, self.adm):
            with self.assertRaises(UserError, msg=user.login), self.env.cr.savepoint():
                self.bd.with_user(user).write({'state': 'open'})
        self.assertEqual(self.bd.state, 'closed')

    def test_br22_distributor_cancel_only_while_open(self):
        """BR-22: the distributor's cancellation (staged service path) is refused once the day is closing."""
        inv = self._sale(1)
        self.day.with_user(self.whk).action_start_closing()
        with self.assertRaisesRegex(DistSyncError, 'DAY_LOCKED'):
            inv._dist_cancel(self.cancel_reason, '', 'distributor')
        self.assertEqual(inv.state, 'synced')

    def test_br33_price_not_editable(self):
        """BR-33 / FLD-01: the line price cannot be changed, not even by a Supervisor or an Admin."""
        line = self._sale(1).line_ids[:1]
        for user in (self.sup, self.adm):
            with self.assertRaises(UserError, msg=user.login), self.env.cr.savepoint():
                line.with_user(user).write({'price_unit_base': 1.0})

    def test_fr_ret_10_region_snapshot(self):
        """FR-RET-10: a retailer's region change does not move its existing pre-invoices."""
        inv = self._sale(1)
        self.assertEqual(inv.region_id, self.r1)
        self.rt1.with_user(self.sup).write({'region_id': self.r2.id})
        inv.invalidate_recordset()
        self.assertEqual((self.rt1.region_id, inv.region_id), (self.r2, self.r1))


@tagged('post_install', '-at_install')
class TestAuditGapsDaySo(Step6Common):

    def test_fr_set_04_create_day_so(self):
        """FR-SET-04 AC: with no Distribution Customer set, Create Day SO fails with "Missing setting: Distribution
        Customer" (once there is a Cleared day to post; with nothing to post it only says so)."""
        self._sale(1)
        self._clear()
        self.env.cr.execute('UPDATE res_company SET dist_customer_id = NULL WHERE id = %s', [self.c1.id])
        self.c1.invalidate_recordset()
        with self.assertRaisesRegex(UserError, 'Missing setting: Distribution Customer'):
            self._create_day_so()
        self.assertFalse(self.day.sale_order_id)


@tagged('post_install', '-at_install')
class TestAuditGapsStockAndCash(Step6Common):

    def test_br02_pending_day_blocks_close(self):
        """BR-02 AC (scaled): handed less than paid at sale and no approval → the day is Pending and Close fails,
        naming it; after the approval it is no longer Pending."""
        CLOSE.start()
        self.addCleanup(CLOSE.stop)
        self._sale(2, paid=2 * self.price_a)
        self.day.with_user(self.whk).action_start_closing()
        self._validate(self.day._dist_sold_picking())
        self._stock_done()
        self._payment(amount=self.price_a).with_user(self.csh).action_post()
        self.assertEqual(self.day.state, 'pending')
        with self.assertRaisesRegex(UserError, 'Distributor-day %s is Pending, not posted' % self.day.name):
            self.bd.with_user(self.sup).action_close()
        self.assertEqual(self.bd.state, 'open')
        self.env['dist.cash.approve.wizard'].with_user(self.sup).create(
            {'distributor_day_id': self.day.id, 'reason_id': self.shortage.id}).action_confirm()
        self.assertEqual(self.day.state, 'cleared')

    def test_br36_fr_stk_02_difference_is_informational(self):
        """BR-36 / FR-STK-02 / OOS-05 / OOS-29 (DEC-063/064): a van stock difference (here one unit gone without a recorded move) is
        shown in RPT-01 and blocks nothing: Stock done applies at once and the day state follows cash only."""
        self._sale(3)
        self.day.with_user(self.whk).action_start_closing()
        self._validate(self.day._dist_sold_picking())
        # FIXTURE-ONLY: one unit leaves the van without any transfer, scrap or count
        self.env['stock.quant']._update_available_quantity(self.prod_a, self.v1.location_id, -1)
        self.assertIs(self.day.with_user(self.whk).action_stock_done(), True, 'no warning wizard, no refusal')
        self.assertEqual(self.day.state, 'cleared')
        row = self.env['dist.report.daily.stock'].search([('distributor_day_id', '=', self.day.id), ('product_id', '=', self.prod_a.id)])
        self.assertEqual((row.opening_qty, row.distributed_qty, row.kept_qty, row.difference_qty), (4.0, 3.0, 0.0, 1.0))
        self._create_day_so()
        self.assertEqual(self.day.state, 'posted')

    def test_ts15_carton_sale_reaches_the_day_so(self):
        """TS-15 (backend part; scanning is the app, Step 10): 2 cartons of 24 = 48 base units, the carton price is 24
        unit prices, subtotal 2 cartons; the Day SO line carries the 48 base units (FR-SO-02, SDD-05)."""
        self.env['stock.quant']._update_available_quantity(self.prod_b, self.v1.location_id, 48)   # FIXTURE-ONLY stock
        price_b = self.c1.dist_pricelist_id._get_product_price(self.prod_b, 1.0)
        type(self).n += 1
        inv = self.env['dist.pre.invoice']._dist_create_from_sync(self.day, {
            'client_uuid': 'ts15-%s' % self.n, 'retailer_id': self.rt1.id, 'date_sale': fields.Datetime.now(),
            'amount_paid_at_sale': 0.0,
            'lines': [{'product_id': self.prod_b.id, 'packaging_id': self.carton.id, 'qty_entered': 2, 'price_unit_base': price_b}]})
        line = inv.line_ids
        self.assertEqual((line.qty_entered, line.qty_base), (2.0, 48.0))
        self.assertAlmostEqual(line.price_unit_entered, 24 * price_b)
        self.assertAlmostEqual(line.price_subtotal, 48 * price_b)
        self._clear()
        self._create_day_so()
        so_line = self.day.sale_order_id.order_line.filtered(lambda l: l.product_id == self.prod_b)
        self.assertEqual(so_line.product_uom_qty, 48.0)
