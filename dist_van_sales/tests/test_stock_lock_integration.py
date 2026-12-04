import uuid

import psycopg2

from odoo import SUPERUSER_ID, api, fields
from odoo.exceptions import UserError
from odoo.service.model import retrying
from odoo.tests import tagged
from odoo.tests.common import TransactionCase, new_test_user
from odoo.tools import mute_logger

ADM = 'dist_van_sales.group_dist_admin'


class _LockFixture(TransactionCase):
    """Committed company fixture for the lock proofs (no tests of its own)."""

    def setUp(self):
        super().setUp()
        if not self.env.cr.dbname.startswith('dvs_test_'):
            self.skipTest('commits data: runs only on disposable dvs_test_* databases')
        tag = uuid.uuid4().hex[:5]
        with self.registry.cursor() as cr:
            env = api.Environment(cr, SUPERUSER_ID, {})
            company = env['res.company'].create({'name': 'Lock int %s' % tag, 'country_id': env.ref('base.sy').id})
            env = env(context={'allowed_company_ids': company.ids})
            group = env['account.tax.group'].create({'name': 'LI %s' % tag, 'company_id': company.id,
                                                     'country_id': company.account_fiscal_country_id.id})
            company.write({
                'dist_pricelist_id': env['product.pricelist'].create({'name': 'PL %s' % tag, 'company_id': company.id}).id,
                'dist_customer_id': env['res.partner'].create({'name': 'DC %s' % tag}).id,
                'dist_sales_tax_id': env['account.tax'].create({
                    'name': 'LI tax %s' % tag, 'amount': 10, 'price_include': True, 'type_tax_use': 'sale',
                    'company_id': company.id, 'tax_group_id': group.id,
                    'country_id': company.account_fiscal_country_id.id}).id})
            wh = env['stock.warehouse'].create({'name': 'LI %s' % tag, 'code': 'L' + tag[:4].upper(), 'company_id': company.id})
            cfg = env['dist.warehouse.config'].create({'warehouse_id': wh.id})
            cfg._dist_initialize_missing()  # superuser fixture (SE-02 body)
            product = env['product.product'].create({'name': 'LI prod %s' % tag, 'type': 'product',
                                                     'dist_sold_by_distributors': True, 'company_id': company.id})
            tpl = env['dist.load.template'].create({'name': 'LI tpl', 'company_id': company.id,
                                                    'line_ids': [(0, 0, {'product_id': product.id, 'quantity': 8})]})
            adm = new_test_user(env, login='li_adm_%s' % tag, company_id=company.id, company_ids=[(6, 0, company.ids)],
                                groups=ADM + ',base.group_erp_manager,base.group_partner_manager')
            region = env['dist.region'].create({'name': 'LI region', 'code': 'LI%s' % tag[:3], 'company_id': company.id})
            wiz = env['dist.distributor.account.wizard'].with_user(adm).create({
                'name': 'LI dist', 'login': 'li_d_%s' % tag, 'password': 'Initial1', 'region_id': region.id, 'phone': '0999'})
            distributor = env['dist.distributor'].browse(wiz.action_create_account()['res_id'])
            van = env['dist.vehicle'].create({'name': 'LI van', 'plate_number': 'LI-%s' % tag, 'home_warehouse_id': wh.id,
                                              'default_template_id': tpl.id, 'company_id': company.id})
            van._dist_system().write({'distributor_id': distributor.id})  # FIXTURE-ONLY (W-02 not available)
            wiz2 = env['dist.distributor.account.wizard'].with_user(adm).create({
                'name': 'LI dist 2', 'login': 'li_d2_%s' % tag, 'password': 'Initial1', 'region_id': region.id, 'phone': '0998'})
            distributor2 = env['dist.distributor'].browse(wiz2.action_create_account()['res_id'])
            van2 = env['dist.vehicle'].create({'name': 'LI van 2', 'plate_number': 'LJ-%s' % tag, 'home_warehouse_id': wh.id,
                                               'default_template_id': tpl.id, 'company_id': company.id})
            van2._dist_system().write({'distributor_id': distributor2.id})  # FIXTURE-ONLY
            van3 = env['dist.vehicle'].create({'name': 'LI van 3', 'plate_number': 'LK-%s' % tag, 'home_warehouse_id': wh.id,
                                               'default_template_id': tpl.id, 'company_id': company.id})
            History = env['dist.assignment.history'].with_user(adm)
            History._dist_record_assignment(distributor, 'vehicle', vehicle=van, handover_mode='zero_stock')
            History._dist_record_assignment(distributor2, 'vehicle', vehicle=van2, handover_mode='zero_stock')
            wh_b = env['stock.warehouse'].create({'name': 'LIB %s' % tag, 'code': 'M' + tag[:4].upper(), 'company_id': company.id})
            env['dist.warehouse.config'].create({'warehouse_id': wh_b.id})._dist_initialize_missing()
            Quant = env['stock.quant']
            Quant._update_available_quantity(product, van.location_id, 5)
            Quant._update_available_quantity(product, wh.lot_stock_id, 100)
            reason = env['dist.scrap.reason'].create({'name': 'LI broken', 'code': 'LIB%s' % tag[:3], 'company_id': company.id})
            bd = env['dist.business.day'].browse(env['dist.business.day'].with_user(adm).action_open_today()['res_id'])
            topup = env['dist.topup.wizard'].with_user(adm).create({'vehicle_id': van.id, 'business_day_id': bd.id,
                                                                    'template_id': tpl.id})
            topup._onchange_template_id()
            load = env['stock.picking'].browse(topup.action_confirm()['res_id'])
            self._prepare(load)
            back = env['stock.picking'].create({  # kind-less internal transfer van → stock
                'picking_type_id': wh.int_type_id.id, 'location_id': van.location_id.id, 'location_dest_id': wh.lot_stock_id.id,
                'move_ids': [(0, 0, {'name': 'back', 'product_id': product.id, 'product_uom_qty': 1,
                                     'product_uom': product.uom_id.id, 'location_id': van.location_id.id,
                                     'location_dest_id': wh.lot_stock_id.id})]})
            self._prepare(back)
            loose = env['stock.move'].create({'name': 'loose', 'product_id': product.id, 'product_uom_qty': 1,
                                              'product_uom': product.uom_id.id, 'location_id': van.location_id.id,
                                              'location_dest_id': wh.lot_stock_id.id, 'company_id': company.id})
            loose._action_confirm()
            loose.quantity = 1
            loose.picked = True
            scrap = env['stock.scrap'].create({'product_id': product.id, 'scrap_qty': 1, 'location_id': van.location_id.id,
                                               'company_id': company.id, 'dist_scrap_reason_ids': [(6, 0, reason.ids)]})
            quant = Quant.search([('location_id', '=', van.location_id.id), ('product_id', '=', product.id)])
            receipt = env['stock.picking'].create({
                'picking_type_id': wh.in_type_id.id, 'location_id': env.ref('stock.stock_location_suppliers').id,
                'location_dest_id': wh.lot_stock_id.id,
                'move_ids': [(0, 0, {'name': 'in', 'product_id': product.id, 'product_uom_qty': 3, 'product_uom': product.uom_id.id,
                                     'location_id': env.ref('stock.stock_location_suppliers').id,
                                     'location_dest_id': wh.lot_stock_id.id})]})
            self._prepare(receipt)
            self.ids_ = {'company': company.id, 'adm': adm.id, 'van': van.id, 'bd': bd.id, 'day': load.dist_distributor_day_id.id,
                         'load': load.id, 'back': back.id, 'loose': loose.id, 'scrap': scrap.id, 'quant': quant.id,
                         'receipt': receipt.id, 'distributor': distributor.id, 'distributor2': distributor2.id, 'van2': van2.id, 'van3': van3.id, 'wh_b': wh_b.id, 'int_type': wh.int_type_id.id, 'stock': wh.lot_stock_id.id, 'tpl': tpl.id, 'product': product.id}
            cr.commit()

    @staticmethod
    def _prepare(picking):
        picking.action_confirm()
        for move in picking.move_ids:
            move.quantity = move.product_uom_qty
        picking.move_ids.picked = True

    # ------------------------------------------------------------------ helpers
    def _env(self, cr, uid=SUPERUSER_ID):
        return api.Environment(cr, uid, {'allowed_company_ids': [self.ids_['company']]})

    def _hold_van(self):
        """A: takes the van lock and keeps its transaction open."""
        cr = self.registry.cursor()
        self._env(cr)['dist.vehicle'].browse(self.ids_['van'])._dist_lock_van()
        return cr

    def _close(self, *crs):
        for cr in crs:
            cr.rollback()
            cr.close()

    def _assert_blocked(self, call):
        """B: the entry point must wait for the van lock (lock_timeout → LockNotAvailable) before
        any stock mutation."""
        cr = self.registry.cursor()
        try:
            cr.execute("SET LOCAL lock_timeout = '300ms'")
            with mute_logger('odoo.sql_db'), self.assertRaises(psycopg2.errors.LockNotAvailable):
                call(self._env(cr))
        finally:
            self._close(cr)



@tagged('post_install', '-at_install', 'dist_concurrency', 'dist_van_lock')
class TestStockLockIntegration(_LockFixture):
    """Gate P-S2-2…5 / DEC-105 (assignment 14): the versioned lock taken by the real Odoo stock
    entry points. Separate committed transactions; disposable dvs_test_* databases only."""

    def test_entry_points_wait_for_the_van_lock(self):
        """P-S2-2/3: each stock entry point touching the van takes the lock before mutating."""
        holder = self._hold_van()
        try:
            i = self.ids_
            calls = {
                'load picking button_validate (WHK/ADM path)':
                    lambda env: env['stock.picking'].browse(i['load']).with_user(i['adm']).button_validate(),
                'kind-less internal picking van→stock':
                    lambda env: env['stock.picking'].browse(i['back']).button_validate(),
                'stock.move._action_done without picking':
                    lambda env: env['stock.move'].browse(i['loose'])._action_done(),
                'scrap action_validate':
                    lambda env: env['stock.scrap'].browse(i['scrap']).action_validate(),
                '_dist_ensure (manual distributor-day / top-up)':
                    lambda env: env['dist.distributor.day']._dist_ensure(
                        env['dist.distributor'].browse(i['distributor']), env['dist.business.day'].browse(i['bd'])),
            }
            for label, call in calls.items():
                with self.subTest(label):
                    self._assert_blocked(call)
            # assignment 17: a standard apply on van stock is refused before any lock or stock read
            cr = self.registry.cursor()
            try:
                with self.assertRaisesRegex(UserError, 'Apply van count'):
                    self._env(cr)['stock.quant'].browse(i['quant']).with_user(i['adm']).with_context(
                        inventory_mode=True).action_apply_inventory()
            finally:
                self._close(cr)
        finally:
            self._close(holder)
        with self.registry.cursor() as cr:  # nothing was applied by the blocked calls
            env = self._env(cr)
            self.assertEqual(env['stock.picking'].browse([self.ids_['load'], self.ids_['back']]).mapped('state'), ['assigned', 'assigned'])
            self.assertEqual(env['stock.scrap'].browse(self.ids_['scrap']).state, 'draft')
            self.assertEqual(env['stock.quant'].browse(self.ids_['quant']).quantity, 5)

    def test_unrelated_stock_not_blocked(self):
        """Ordinary stock operations not touching a van complete while a van lock is held."""
        holder = self._hold_van()
        cr = self.registry.cursor()
        try:
            cr.execute("SET LOCAL lock_timeout = '300ms'")
            receipt = self._env(cr)['stock.picking'].browse(self.ids_['receipt'])
            receipt.button_validate()
            self.assertEqual(receipt.state, 'done')
        finally:
            self._close(cr, holder)

    def test_load_validation_stale_after_day_transition(self):
        """P-S2-4: B's snapshot predates a committed BD/day transition that locked the day (as BD
        close / Start closing do). B's validation fails with 40001 at the day lock; the standard
        retry re-runs it on fresh data and the guard refuses the load."""
        cr_a, cr_b = self.registry.cursor(), self.registry.cursor()
        try:
            env_b = self._env(cr_b, self.ids_['adm'])
            self.assertEqual(env_b['dist.business.day'].browse(self.ids_['bd']).state, 'open')   # B's snapshot
            env_a = self._env(cr_a)
            day = env_a['dist.distributor.day'].browse(self.ids_['day'])
            day._dist_lock_versioned()                                     # transition lock (FIXTURE of BD close)
            day.business_day_id._dist_system().write({'state': 'closed'})
            env_a.flush_all()
            cr_a.commit()
            load = env_b['stock.picking'].browse(self.ids_['load'])
            with mute_logger('odoo.sql_db'), self.assertRaises(psycopg2.errors.SerializationFailure) as cm:
                load.button_validate()
            self.assertEqual(cm.exception.pgcode, '40001')
            cr_b.rollback()
            env_b.invalidate_all()
            with mute_logger('odoo.service.model', 'odoo.sql_db'), self.assertRaises(UserError) as cm2:
                retrying(lambda: env_b['stock.picking'].browse(self.ids_['load']).button_validate(), env_b)
            self.assertIn('can be validated only while its Business Day is open', str(cm2.exception))
            cr_b.rollback()
            self.assertEqual(env_b['stock.picking'].browse(self.ids_['load']).state, 'assigned')
        finally:
            self._close(cr_a, cr_b)

    def test_stale_scrap_retried_on_fresh_stock(self):
        """P-S2-3: B prepared a van scrap on a stale snapshot while A moved stock out of the van and
        committed; B's lock fails with 40001 and the retry validates on the fresh quantities."""
        cr_a, cr_b = self.registry.cursor(), self.registry.cursor()
        try:
            env_b = self._env(cr_b)
            self.assertEqual(env_b['stock.quant'].browse(self.ids_['quant']).quantity, 5)  # B's snapshot
            env_a = self._env(cr_a)
            env_a['stock.picking'].browse(self.ids_['back']).button_validate()            # A: 1 unit out
            cr_a.commit()
            with mute_logger('odoo.sql_db'), self.assertRaises(psycopg2.errors.SerializationFailure):
                env_b['stock.scrap'].browse(self.ids_['scrap']).action_validate()
            cr_b.rollback()
            env_b.invalidate_all()
            with mute_logger('odoo.service.model', 'odoo.sql_db'):
                retrying(lambda: env_b['stock.scrap'].browse(self.ids_['scrap']).action_validate(), env_b)
            cr_b.commit()
            self.assertEqual(env_b['stock.quant'].browse(self.ids_['quant']).quantity, 3)   # 5 − 1 − 1, applied once
        finally:
            self._close(cr_a, cr_b)

    def test_ensure_serializes_on_business_day(self):
        """P-S3-2: two concurrent first top-ups for the same distributor and BD create one day."""
        cr_a, cr_b = self.registry.cursor(), self.registry.cursor()
        try:
            i = self.ids_
            env_b = self._env(cr_b)
            env_b['dist.distributor.day'].search_count([])                 # B's snapshot
            env_a = self._env(cr_a)
            env_a['dist.distributor.day']._dist_ensure(env_a['dist.distributor'].browse(i['distributor2']),
                                                       env_a['dist.business.day'].browse(i['bd']))
            cr_a.commit()
            with mute_logger('odoo.sql_db'), self.assertRaises(psycopg2.errors.SerializationFailure):
                env_b['dist.distributor.day']._dist_ensure(env_b['dist.distributor'].browse(i['distributor2']),
                                                           env_b['dist.business.day'].browse(i['bd']))
            cr_b.rollback()
            env_b.invalidate_all()
            day = retrying(lambda: env_b['dist.distributor.day']._dist_ensure(
                env_b['dist.distributor'].browse(i['distributor2']), env_b['dist.business.day'].browse(i['bd'])), env_b)
            cr_b.commit()
            self.assertEqual(env_b['dist.distributor.day'].search_count(
                [('business_day_id', '=', i['bd']), ('distributor_id', '=', i['distributor2'])]), 1)
            self.assertTrue(day)
        finally:
            self._close(cr_a, cr_b)

    def test_lock_keeps_write_date(self):
        with self.registry.cursor() as cr:
            env = self._env(cr)
            records = [env['dist.business.day'].browse(self.ids_['bd']), env['dist.distributor.day'].browse(self.ids_['day'])]
            before = [(r.write_date, r.dist_lock_seq) for r in records]
            for r in records:
                r._dist_lock_versioned()
            after = [(r.write_date, r.dist_lock_seq) for r in records]
            cr.rollback()
        self.assertEqual([a[0] for a in after], [b[0] for b in before])
        self.assertEqual([a[1] - b[1] for a, b in zip(after, before)], [1, 1])


@tagged('post_install', '-at_install', 'dist_concurrency')
class TestSettingsBusinessDayRace(TransactionCase):
    """FR-SET-05 / Q-S3-04: concurrent BD opening and settings save of SET-G-01 on one company.
    Committed transactions; disposable dvs_test_* databases only."""

    def setUp(self):
        super().setUp()
        if not self.env.cr.dbname.startswith('dvs_test_'):
            self.skipTest('commits data: runs only on disposable dvs_test_* databases')
        tag = uuid.uuid4().hex[:5]
        with self.registry.cursor() as cr:
            env = api.Environment(cr, SUPERUSER_ID, {})
            company = env['res.company'].create({'name': 'Race %s' % tag, 'country_id': env.ref('base.sy').id})
            env = env(context={'allowed_company_ids': company.ids})
            group = env['account.tax.group'].create({'name': 'R %s' % tag, 'company_id': company.id,
                                                     'country_id': company.account_fiscal_country_id.id})
            company.write({
                'dist_pricelist_id': env['product.pricelist'].create({'name': 'PL %s' % tag, 'company_id': company.id}).id,
                'dist_customer_id': env['res.partner'].create({'name': 'DC %s' % tag}).id,
                'dist_sales_tax_id': env['account.tax'].create({
                    'name': 'R tax %s' % tag, 'amount': 10, 'price_include': True, 'type_tax_use': 'sale',
                    'company_id': company.id, 'tax_group_id': group.id,
                    'country_id': company.account_fiscal_country_id.id}).id})
            other_pl = env['product.pricelist'].create({'name': 'PL2 %s' % tag, 'company_id': company.id})
            adm = new_test_user(env, login='race_adm_%s' % tag, company_id=company.id, company_ids=[(6, 0, company.ids)],
                                groups=ADM)
            self.ids_ = {'company': company.id, 'adm': adm.id, 'other_pl': other_pl.id}
            cr.commit()

    def _env(self, cr, uid=SUPERUSER_ID):
        return api.Environment(cr, uid, {'allowed_company_ids': [self.ids_['company']]})

    def _close(self, *crs):
        for cr in crs:
            cr.rollback()
            cr.close()

    def test_settings_saved_first_bd_open_retries(self):
        """Settings save commits first: the stale BD opening fails with 40001 at the company lock
        and the retry opens the BD with the new settings."""
        cr_a, cr_b = self.registry.cursor(), self.registry.cursor()
        try:
            env_b = self._env(cr_b, self.ids_['adm'])
            env_b['res.company'].browse(self.ids_['company']).dist_pricelist_id         # B's snapshot
            env_a = self._env(cr_a)
            env_a['res.company'].browse(self.ids_['company']).write({'dist_pricelist_id': self.ids_['other_pl']})
            cr_a.commit()
            with mute_logger('odoo.sql_db'), self.assertRaises(psycopg2.errors.SerializationFailure):
                env_b['dist.business.day'].action_open_today()
            cr_b.rollback()
            env_b.invalidate_all()
            action = retrying(lambda: env_b['dist.business.day'].action_open_today(), env_b)
            self.assertEqual(env_b['dist.business.day'].browse(action['res_id']).state, 'open')
            self.assertEqual(env_b['res.company'].browse(self.ids_['company']).dist_pricelist_id.id, self.ids_['other_pl'])
        finally:
            self._close(cr_a, cr_b)

    def test_bd_open_first_stale_settings_save_retries_and_is_refused(self):
        """Fixed race (assignment 15): BD opening commits after the settings save's snapshot. Both
        bump the company coordination row, so the stale save fails with 40001 at that lock; the
        retry sees the open BD and refuses. Nothing is changed."""
        cr_a, cr_b = self.registry.cursor(), self.registry.cursor()
        try:
            env_a = self._env(cr_a)
            env_a['dist.business.day'].search_count([])                                   # A's snapshot
            env_b = self._env(cr_b, self.ids_['adm'])
            env_b['dist.business.day'].action_open_today()
            cr_b.commit()
            company = env_a['res.company'].browse(self.ids_['company'])
            with mute_logger('odoo.sql_db'), self.assertRaises(psycopg2.errors.SerializationFailure):
                company.write({'dist_pricelist_id': self.ids_['other_pl']})
            cr_a.rollback()
            env_a.invalidate_all()
            with mute_logger('odoo.service.model', 'odoo.sql_db'), self.assertRaises(UserError) as cm:
                retrying(lambda: env_a['res.company'].browse(self.ids_['company']).write(
                    {'dist_pricelist_id': self.ids_['other_pl']}), env_a)
            self.assertIn('cannot change while a Business Day', str(cm.exception))
            cr_a.rollback()
            self.assertNotEqual(env_a['res.company'].browse(self.ids_['company']).dist_pricelist_id.id, self.ids_['other_pl'])
        finally:
            self._close(cr_a, cr_b)

    def test_lock_precedes_settings_read_in_bd_open(self):
        """While a settings save holds the coordination row (uncommitted), BD opening waits before
        reading the settings; an unrelated company write and a BD search are not blocked."""
        cr_a, cr_b, cr_c = self.registry.cursor(), self.registry.cursor(), self.registry.cursor()
        try:
            self._env(cr_a)['res.company'].browse(self.ids_['company']).write({'dist_pricelist_id': self.ids_['other_pl']})
            cr_b.execute("SET LOCAL lock_timeout = '300ms'")
            with mute_logger('odoo.sql_db'), self.assertRaises(psycopg2.errors.LockNotAvailable):
                self._env(cr_b, self.ids_['adm'])['dist.business.day'].action_open_today()
            cr_c.execute("SET LOCAL lock_timeout = '300ms'")
            env_c = self._env(cr_c)
            env_c['res.company'].browse(self.ids_['company']).write({'dist_max_open_days': 4})   # unrelated setting
            env_c['res.partner'].create({'name': 'unrelated'})
            env_c.flush_all()
            self.assertEqual(env_c['dist.business.day'].search_count([('company_id', '=', self.ids_['company'])]), 0)
        finally:
            self._close(cr_a, cr_b, cr_c)

    def test_multi_company_save_serializes_with_each_company(self):
        """A save of SET-G-02 on two companies locks both rows in company-id order. A BD opened in the
        second company after the save's snapshot makes the save fail and its retry refuse; the
        first company is not changed either (one transaction)."""
        tag = uuid.uuid4().hex[:5]
        with self.registry.cursor() as cr:
            env = api.Environment(cr, SUPERUSER_ID, {})
            first = env['res.company'].create({'name': 'Race first %s' % tag})
            customer = env['res.partner'].create({'name': 'new DC %s' % tag})
            ids = {'first': first.id, 'customer': customer.id}
            cr.commit()
        both = [ids['first'], self.ids_['company']]
        cr_a, cr_b = self.registry.cursor(), self.registry.cursor()
        try:
            env_a = api.Environment(cr_a, SUPERUSER_ID, {'allowed_company_ids': both})
            env_a['dist.business.day'].search_count([])                                   # A's snapshot
            env_b = self._env(cr_b, self.ids_['adm'])
            env_b['dist.business.day'].action_open_today()
            cr_b.commit()
            with mute_logger('odoo.sql_db'), self.assertRaises(psycopg2.errors.SerializationFailure):
                env_a['res.company'].browse(both).write({'dist_customer_id': ids['customer']})
            cr_a.rollback()
            env_a.invalidate_all()
            with mute_logger('odoo.service.model', 'odoo.sql_db'), self.assertRaises(UserError):
                retrying(lambda: env_a['res.company'].browse(both).write({'dist_customer_id': ids['customer']}), env_a)
            cr_a.rollback()
            self.assertFalse(env_a['res.company'].browse(ids['first']).dist_customer_id)
            env_a['res.company'].browse(ids['first']).write({'dist_customer_id': ids['customer']})  # alone: allowed
            self.assertEqual(env_a['res.company'].browse(ids['first']).dist_customer_id.id, ids['customer'])
        finally:
            self._close(cr_a, cr_b)

    def test_coordination_row_created_with_company(self):
        """Deterministic creation: every company has exactly one row; it cannot be written by users."""
        with self.registry.cursor() as cr:
            env = self._env(cr, self.ids_['adm'])
            state = env['dist.company.state'].search([('company_id', '=', self.ids_['company'])])
            self.assertEqual(len(state), 1)
            with self.assertRaises(UserError):
                state.write({'lock_seq': 0})
            env2 = api.Environment(cr, SUPERUSER_ID, {})
            self.assertFalse(env2['res.company'].with_context(active_test=False).search([]) - env2['dist.company.state'].search([]).company_id)
            cr.rollback()


@tagged('post_install', '-at_install', 'dist_concurrency', 'dist_van_lock')
class TestVehicleFollowupConcurrency(_LockFixture):
    """Vehicle follow-up (assignment 15): W-02 zero stock, archive, home-warehouse change and the
    SE-06 boundary under the versioned van lock, with committed interleavings."""

    def _incoming(self, env, van_id, qty=1):
        """A standard internal transfer warehouse stock → van, validated (stock arrives in the van)."""
        van = env['dist.vehicle'].browse(van_id)
        i = self.ids_
        picking = env['stock.picking'].create({
            'picking_type_id': i['int_type'], 'location_id': i['stock'], 'location_dest_id': van.location_id.id,
            'move_ids': [(0, 0, {'name': 'in', 'product_id': i['product'], 'product_uom_qty': qty,
                                 'product_uom': env['product.product'].browse(i['product']).uom_id.id,
                                 'location_id': i['stock'], 'location_dest_id': van.location_id.id})]})
        picking.action_confirm()
        picking.move_ids.quantity = qty
        picking.move_ids.picked = True
        picking.button_validate()
        env.flush_all()

    def _w02(self, env, van_id, new_id=False):
        wiz = env['dist.vehicle.reassign.wizard'].create({'vehicle_id': van_id, 'new_distributor_id': new_id, 'mode': 'zero_stock'})
        return wiz.action_confirm()

    def _stale_then_retry(self, before, commit_other, call):
        """B takes its snapshot (``before``), A commits ``commit_other``; B's ``call`` must fail with
        40001 and its retry must raise UserError. Returns the retry's message."""
        cr_a, cr_b = self.registry.cursor(), self.registry.cursor()
        try:
            env_b = self._env(cr_b, self.ids_['adm'])
            before(env_b)
            commit_other(self._env(cr_a, self.ids_['adm']))
            cr_a.commit()
            with mute_logger('odoo.sql_db'), self.assertRaises(psycopg2.errors.SerializationFailure):
                call(env_b)
            cr_b.rollback()
            env_b.invalidate_all()
            with mute_logger('odoo.service.model', 'odoo.sql_db'), self.assertRaises(UserError) as cm:
                retrying(lambda: call(env_b), env_b)
            return str(cm.exception)
        finally:
            self._close(cr_a, cr_b)

    def _commit(self, fn):
        with self.registry.cursor() as cr:
            fn(self._env(cr, self.ids_['adm']))
            cr.commit()

    def test_w02_stale_after_incoming_stock(self):
        msg = self._stale_then_retry(lambda e: e['dist.vehicle'].browse(self.ids_['van2']).distributor_id.id,
                                     lambda e: self._incoming(e(su=True), self.ids_['van2']),
                                     lambda e: self._w02(e, self.ids_['van2']))
        self.assertIn('Handover count', msg)

    def test_w02_stale_after_distributor_day_created(self):
        i = self.ids_
        msg = self._stale_then_retry(lambda e: e['dist.distributor.day'].search_count([]),
                                     lambda e: e['dist.distributor.day']._dist_ensure(
                                         e['dist.distributor'].browse(i['distributor2']), e['dist.business.day'].browse(i['bd'])),
                                     lambda e: self._w02(e, i['van2']))
        self.assertIn('open or closing distributor-day', msg)

    def test_ensure_stale_after_unassignment(self):
        i = self.ids_
        msg = self._stale_then_retry(lambda e: e['dist.vehicle'].browse(i['van2']).distributor_id.id,
                                     lambda e: self._w02(e, i['van2']),
                                     lambda e: e['dist.distributor.day']._dist_ensure(
                                         e['dist.distributor'].browse(i['distributor2']), e['dist.business.day'].browse(i['bd'])))
        self.assertIn('no vehicle', msg)

    def test_two_w02_for_one_distributor(self):
        """D2 freed, then assigned to van2 by A; B (stale) assigns D2 to van3: 40001 at the
        distributor lock, retry refused; exactly one open row for D2."""
        i = self.ids_
        self._commit(lambda e: self._w02(e, i['van2']))
        msg = self._stale_then_retry(lambda e: e['dist.distributor'].browse(i['distributor2']).vehicle_id.id,
                                     lambda e: self._w02(e, i['van2'], i['distributor2']),
                                     lambda e: self._w02(e, i['van3'], i['distributor2']))
        self.assertIn('already has vehicle', msg)
        with self.registry.cursor() as cr:
            env = self._env(cr)
            self.assertEqual(env['dist.assignment.history'].search_count(
                [('distributor_id', '=', i['distributor2']), ('date_to', '=', False), ('assignment_type', '=', 'vehicle')]), 1)

    def test_archive_stale_after_incoming_stock(self):
        i = self.ids_
        self._commit(lambda e: self._w02(e, i['van2']))
        msg = self._stale_then_retry(lambda e: e['dist.vehicle'].browse(i['van2']).active,
                                     lambda e: self._incoming(e(su=True), i['van2']),
                                     lambda e: e['dist.vehicle'].browse(i['van2']).action_archive())
        self.assertIn('zero stock', msg)

    def test_home_warehouse_change_waits_and_retries(self):
        i = self.ids_
        holder = self._hold_van_id(i['van3'])
        try:
            self._assert_blocked(lambda e: e['dist.vehicle'].browse(i['van3']).with_user(i['adm']).write({'home_warehouse_id': i['wh_b']}))
        finally:
            self._close(holder)
        msg = self._stale_then_retry(lambda e: e['dist.vehicle'].browse(i['van3']).home_warehouse_id.id,
                                     lambda e: self._incoming(e(su=True), i['van3']),
                                     lambda e: e['dist.vehicle'].browse(i['van3']).write({'home_warehouse_id': i['wh_b']}))
        self.assertIn('zero stock', msg)

    def _draft_to_van(self, env, van_id):
        """A draft standard internal transfer warehouse stock → van (not validated)."""
        i = self.ids_
        van = env['dist.vehicle'].browse(van_id)
        picking = env['stock.picking'].create({
            'picking_type_id': i['int_type'], 'location_id': i['stock'], 'location_dest_id': van.location_id.id,
            'move_ids': [(0, 0, {'name': 'draft in', 'product_id': i['product'], 'product_uom_qty': 1,
                                 'product_uom': env['product.product'].browse(i['product']).uom_id.id,
                                 'location_id': i['stock'], 'location_dest_id': van.location_id.id})]})
        env.flush_all()
        return picking

    def test_d24_draft_transfer_waits_for_the_van_lock(self):
        """FR-VEH-04 (b) (DEC-116): creating a draft transfer to a van waits for the van lock."""
        i = self.ids_
        holder = self._hold_van_id(i['van3'])
        try:
            self._assert_blocked(lambda e: self._draft_to_van(e(su=True), i['van3']))
        finally:
            self._close(holder)

    def test_d24_home_warehouse_change_stale_after_draft_transfer(self):
        """FR-VEH-04 (b): a draft transfer to the van committed after the change's snapshot makes the change fail
        with 40001; its retry sees the transfer and refuses. Nothing is moved."""
        i = self.ids_
        msg = self._stale_then_retry(lambda e: e['dist.vehicle'].browse(i['van3']).home_warehouse_id.id,
                                     lambda e: self._draft_to_van(e(su=True), i['van3']),
                                     lambda e: e['dist.vehicle'].browse(i['van3']).write({'home_warehouse_id': i['wh_b']}))
        self.assertIn('not done or cancelled', msg)
        with self.registry.cursor() as cr:
            self.assertNotEqual(self._env(cr)['dist.vehicle'].browse(i['van3']).home_warehouse_id.id, i['wh_b'])

    def test_d24_draft_transfer_stale_after_home_warehouse_change(self):
        """The other order: a change committed after the transfer's snapshot makes the transfer creation fail with
        40001; its retry runs on the moved van (a new transfer after the change is ordinary business)."""
        i = self.ids_
        cr_a, cr_b = self.registry.cursor(), self.registry.cursor()
        try:
            env_b = self._env(cr_b)
            env_b['dist.vehicle'].browse(i['van3']).home_warehouse_id.id
            self._env(cr_a, i['adm'])['dist.vehicle'].browse(i['van3']).write({'home_warehouse_id': i['wh_b']})
            cr_a.commit()
            with mute_logger('odoo.sql_db'), self.assertRaises(psycopg2.errors.SerializationFailure):
                self._draft_to_van(env_b, i['van3'])
            cr_b.rollback()
            env_b.invalidate_all()
            picking = retrying(lambda: self._draft_to_van(env_b, i['van3']), env_b)
            self.assertEqual(picking.location_dest_id, env_b['dist.vehicle'].browse(i['van3']).location_id)
        finally:
            self._close(cr_a, cr_b)

    def test_se06_count_stale_after_van_move(self):
        """A-17 boundary: a count prepared on a stale snapshot fails with 40001 at the van lock; the
        retry compares the expected quantity with fresh stock and refuses; nothing applied."""
        i = self.ids_
        def count(env):
            quant = env['stock.quant'].browse(i['quant'])
            line = {'product_id': quant.product_id.id, 'location_id': quant.location_id.id, 'expected_qty': 5,
                    'counted_qty': 4}
            return env['dist.vehicle'].browse(i['van'])._dist_apply_van_count([line], 'handover')
        msg = self._stale_then_retry(lambda e: e['stock.quant'].browse(i['quant']).quantity,
                                     lambda e: self._incoming(e(su=True), i['van']),
                                     count)
        self.assertIn('changed', msg)
        with self.registry.cursor() as cr:
            self.assertEqual(self._env(cr)['stock.quant'].browse(i['quant']).quantity, 6)

    def _hold_van_id(self, van_id):
        cr = self.registry.cursor()
        self._env(cr)['dist.vehicle'].browse(van_id)._dist_lock_van()
        return cr

    # ------------------------------------------------------------------ assignment 16: count workflows
    def _gate(self):
        from unittest.mock import patch
        from odoo.addons.dist_van_sales.models import van_count as se06
        gate = patch.object(se06, 'VAN_COUNT_APPLY_ENABLED', True)
        gate.start()
        self.addCleanup(gate.stop)

    def test_warehouse_count_retry_after_van_move(self):
        """Apply van count: B opened and committed its confirmation; A validates a van move; B's
        confirm fails with 40001 at the van lock and its retry is refused (revision changed)."""
        self._gate()
        i = self.ids_
        with self.registry.cursor() as cr:                     # count entered and confirmation opened
            env = self._env(cr, i['adm'])
            q = env['stock.quant'].browse(i['quant']).with_context(inventory_mode=True)
            q.inventory_quantity = 4
            wizard_id = env['dist.vehicle'].browse(i['van']).action_apply_van_count()['res_id']
            cr.commit()
        msg = self._stale_then_retry(lambda e: e['dist.van.count.wizard'].browse(wizard_id).state,
                                     lambda e: self._incoming(e(su=True), i['van']),
                                     lambda e: e['dist.van.count.wizard'].browse(wizard_id).action_confirm())
        self.assertIn('changed since the count was opened', msg)
        with self.registry.cursor() as cr:
            env = self._env(cr)
            self.assertEqual(env['dist.van.count.wizard'].browse(wizard_id).state, 'draft')
            self.assertEqual(env['stock.quant'].browse(i['quant']).quantity, 6)
            self.assertFalse(env['stock.move'].search_count([('is_inventory', '=', True),
                                                             ('location_id', '=', env['dist.vehicle'].browse(i['van']).location_id.id)]))

    def test_warehouse_count_applies_once_under_concurrency(self):
        """Two transactions confirm the same count: the first commits; the second fails with 40001
        and its retry is refused as already applied; exactly one set of inventory moves."""
        self._gate()
        i = self.ids_
        with self.registry.cursor() as cr:
            env = self._env(cr, i['adm'])
            env['stock.quant'].browse(i['quant']).with_context(inventory_mode=True).inventory_quantity = 3
            wizard_id = env['dist.vehicle'].browse(i['van']).action_apply_van_count()['res_id']
            cr.commit()
        msg = self._stale_then_retry(lambda e: e['dist.van.count.wizard'].browse(wizard_id).state,
                                     lambda e: e['dist.van.count.wizard'].browse(wizard_id).action_confirm(),
                                     lambda e: e['dist.van.count.wizard'].browse(wizard_id).action_confirm())
        self.assertIn('already applied', msg)
        with self.registry.cursor() as cr:
            env = self._env(cr)
            wizard = env['dist.van.count.wizard'].browse(wizard_id)
            self.assertEqual((wizard.state, len(wizard.move_ids), env['stock.quant'].browse(i['quant']).quantity),
                             ('done', 1, 3))

    def test_handover_retry_after_van_move(self):
        """W-02 handover count opened (committed snapshot of the van revision) on van2 after stock
        arrived; a later committed van move makes the confirm fail with 40001 and the retry refuse;
        no reassignment, no history change, no inventory move."""
        self._gate()
        i = self.ids_
        self._commit(lambda e: self._incoming(e(su=True), i['van2'], 2))
        with self.registry.cursor() as cr:
            env = self._env(cr, i['adm'])
            Wizard = env['dist.vehicle.reassign.wizard'].with_context(default_vehicle_id=i['van2'])
            defaults = Wizard.default_get(['line_ids'])
            wizard_id = Wizard.create({'vehicle_id': i['van2'], 'mode': 'handover_count',
                                       'line_ids': [(0, 0, dict(c[2], counted_qty=1)) for c in defaults['line_ids']]}).id
            cr.commit()
        msg = self._stale_then_retry(lambda e: e['dist.vehicle.reassign.wizard'].browse(wizard_id).state,
                                     lambda e: self._incoming(e(su=True), i['van2']),
                                     lambda e: e['dist.vehicle.reassign.wizard'].browse(wizard_id).action_confirm())
        self.assertIn('changed since the count was opened', msg)
        with self.registry.cursor() as cr:
            env = self._env(cr)
            van2 = env['dist.vehicle'].browse(i['van2'])
            self.assertEqual(van2.distributor_id.id, i['distributor2'])
            self.assertEqual(env['dist.assignment.history'].search_count([('vehicle_id', '=', i['van2']), ('date_to', '=', False)]), 1)
            self.assertFalse(env['stock.move'].search_count([('is_inventory', '=', True), ('location_id', '=', van2.location_id.id)]))


@tagged('post_install', '-at_install', 'dist_concurrency')
class TestStep4Concurrency(_LockFixture):
    """Assignment 17 Step 4: cancellation against Start closing, a sale against Start closing, and
    simultaneous collections, in committed transactions (the normal Odoo request transaction and
    its standard retry)."""

    def setUp(self):
        super().setUp()
        i = self.ids_
        with self.registry.cursor() as cr:
            env = self._env(cr, i['adm'])
            sup_env = env(su=True)
            self._incoming_env(sup_env, i['van2'], 10)
            dist2 = env['dist.distributor'].browse(i['distributor2'])
            retailer = env['dist.retailer']._dist_system().create({'name': 'LI shop', 'shop_name': 'LI shop', 'phone': '0911',
                                                                   'region_id': dist2.region_id.id, 'company_id': i['company']})
            day = env['dist.distributor.day']._dist_ensure(dist2, env['dist.business.day'].browse(i['bd']))
            reason = env['dist.cancel.reason'].create({'name': 'LI reason', 'code': 'LIR%s' % i['company'], 'company_id': i['company']})
            price = env['res.company'].browse(i['company']).dist_pricelist_id._get_product_price(
                env['product.product'].browse(i['product']), 1.0)
            inv = sup_env['dist.pre.invoice']._dist_create_from_sync(day, self._sale_vals('pre-%s' % day.id, retailer, 4, price))
            self.ids_.update({'day2': day.id, 'retailer': retailer.id, 'reason': reason.id, 'price': price, 'inv': inv.id})
            cr.commit()

    def _sale_vals(self, uuid, retailer, qty, price):
        return {'client_uuid': uuid, 'retailer_id': retailer.id if hasattr(retailer, 'id') else retailer,
                'date_sale': fields.Datetime.now(),
                'lines': [{'product_id': self.ids_['product'], 'qty_entered': qty, 'price_unit_base': price}]}

    def _incoming_env(self, env, van_id, qty):
        i = self.ids_
        van = env['dist.vehicle'].browse(van_id)
        picking = env['stock.picking'].create({
            'picking_type_id': i['int_type'], 'location_id': i['stock'], 'location_dest_id': van.location_id.id,
            'move_ids': [(0, 0, {'name': 'in', 'product_id': i['product'], 'product_uom_qty': qty,
                                 'product_uom': env['product.product'].browse(i['product']).uom_id.id,
                                 'location_id': i['stock'], 'location_dest_id': van.location_id.id})]})
        picking.action_confirm()
        picking.move_ids.quantity = qty
        picking.move_ids.picked = True
        picking.button_validate()

    def _race(self, before, first, second):
        cr_a, cr_b = self.registry.cursor(), self.registry.cursor()
        try:
            env_b = self._env(cr_b, self.ids_['adm'])
            before(env_b)
            first(self._env(cr_a, self.ids_['adm']))
            cr_a.commit()
            with mute_logger('odoo.sql_db'), self.assertRaises(psycopg2.errors.SerializationFailure):
                second(env_b)
            cr_b.rollback()
            env_b.invalidate_all()
            with mute_logger('odoo.service.model', 'odoo.sql_db'):
                try:
                    result = retrying(lambda: second(env_b), env_b)
                    cr_b.commit()
                    return None, result
                except UserError as e:
                    cr_b.rollback()
                    return str(e), None
        finally:
            self._close(cr_a, cr_b)

    def _cancel(self, env):
        i = self.ids_
        return env['dist.pre.invoice'].browse(i['inv'])._dist_cancel(env['dist.cancel.reason'].browse(i['reason']), '', 'supervisor')

    def _start_closing(self, env):
        return env['dist.distributor.day'].browse(self.ids_['day2']).action_start_closing()

    def _sold_qty(self):
        with self.registry.cursor() as cr:
            env = self._env(cr)
            sold = env['dist.distributor.day'].browse(self.ids_['day2'])._dist_sold_picking()
            return sold.state, sum(sold.move_ids.filtered(lambda m: m.state != 'cancel').mapped('product_uom_qty'))

    def test_cancel_then_stale_start_closing(self):
        """Cancellation commits first: the stale Start closing fails with 40001 and its retry builds
        the sold transfer without the cancelled pre-invoice (none at all here)."""
        error, _r = self._race(lambda e: e['dist.pre.invoice'].browse(self.ids_['inv']).state, self._cancel, self._start_closing)
        self.assertIsNone(error)
        self.assertEqual(self._sold_qty(), (False, 0))

    def test_start_closing_then_stale_cancel(self):
        """Start closing commits first: the stale cancellation fails with 40001, the retry cancels on
        the Closing day and reduces the sold transfer to zero (cancelled)."""
        error, _r = self._race(lambda e: e['dist.distributor.day'].browse(self.ids_['day2']).state, self._start_closing, self._cancel)
        self.assertIsNone(error)
        with self.registry.cursor() as cr:
            env = self._env(cr)
            sold = env['stock.picking'].search([('dist_distributor_day_id', '=', self.ids_['day2']), ('dist_transfer_kind', '=', 'sold')])
            self.assertEqual((sold.state, env['dist.pre.invoice'].browse(self.ids_['inv']).state), ('cancel', 'cancelled'))

    def test_sale_against_start_closing(self):
        """A sale prepared on a stale snapshot after Start closing committed: 40001, then DAY_LOCKED."""
        i = self.ids_
        error, _r = self._race(lambda e: e['dist.distributor.day'].browse(i['day2']).state, self._start_closing,
                               lambda e: e['dist.pre.invoice'].sudo()._dist_create_from_sync(
                                   e['dist.distributor.day'].browse(i['day2']),
                                   self._sale_vals('late-%s' % i['day2'], i['retailer'], 1, i['price'])))
        self.assertIn('DAY_LOCKED', error)

    def test_simultaneous_collections(self):
        """Two collections of 3 against amount due 4: the first commits; the second fails with 40001
        at the pre-invoice lock and its retry is refused (COLLECTION_EXCEEDS_DUE); due stays ≥ 0."""
        i = self.ids_
        def collect(uuid):
            return lambda e: e['dist.collection'].sudo()._dist_create_from_sync(
                e['dist.distributor.day'].browse(i['day2']),
                {'client_uuid': uuid, 'pre_invoice_id': i['inv'], 'amount': 3 * i['price'], 'date_collected': fields.Datetime.now()})
        error, _r = self._race(lambda e: e['dist.pre.invoice'].browse(i['inv']).amount_due, collect('c1-%s' % i['inv']),
                               collect('c2-%s' % i['inv']))
        self.assertIn('COLLECTION_EXCEEDS_DUE', error)
        with self.registry.cursor() as cr:
            inv = self._env(cr)['dist.pre.invoice'].browse(i['inv'])
            self.assertAlmostEqual(inv.amount_due, i['price'])

    # ------------------------------------------------------------------ assignment 18: sold transfer races
    def _second_sale_and_closing(self):
        i = self.ids_
        with self.registry.cursor() as cr:
            env = self._env(cr, i['adm'])(su=True)
            day = env['dist.distributor.day'].browse(i['day2'])
            small = env['dist.pre.invoice']._dist_create_from_sync(day, self._sale_vals('small-%s' % day.id, i['retailer'], 2, i['price']))
            env['dist.distributor.day'].browse(i['day2']).with_user(i['adm']).action_start_closing()
            cr.commit()
            return small.id

    def _validate_sold(self, env):
        sold = env['dist.distributor.day'].browse(self.ids_['day2'])._dist_sold_picking()
        for move in sold.move_ids:
            move.quantity = move.product_uom_qty
        sold.move_ids.picked = True
        return sold.button_validate()

    def test_cancellation_then_stale_validation(self):
        """W-04 reduces the sold demand and commits; a validation prepared earlier fails with 40001
        and its retry validates exactly the remaining pre-invoice total."""
        small = self._second_sale_and_closing()
        i = self.ids_
        error, _r = self._race(lambda e: e['dist.distributor.day'].browse(i['day2'])._dist_sold_picking().move_ids.product_uom_qty,
                               lambda e: e['dist.pre.invoice'].browse(small)._dist_cancel(
                                   e['dist.cancel.reason'].browse(i['reason']), '', 'supervisor'),
                               self._validate_sold)
        self.assertIsNone(error)
        with self.registry.cursor() as cr:
            sold = self._env(cr)['stock.picking'].search([('dist_distributor_day_id', '=', i['day2']), ('dist_transfer_kind', '=', 'sold')])
            self.assertEqual((sold.state, sold.move_ids.quantity), ('done', 4.0))

    def test_validation_then_stale_cancellation(self):
        """The sold transfer is validated and commits; the stale cancellation fails with 40001 and its
        retry creates a draft sold_reverse; availability returns only when it is validated."""
        small = self._second_sale_and_closing()
        i = self.ids_
        error, _r = self._race(lambda e: e['dist.pre.invoice'].browse(small).state, self._validate_sold,
                               lambda e: e['dist.pre.invoice'].browse(small)._dist_cancel(
                                   e['dist.cancel.reason'].browse(i['reason']), '', 'supervisor'))
        self.assertIsNone(error)
        with self.registry.cursor() as cr:
            env = self._env(cr)
            reverse = env['stock.picking'].search([('dist_distributor_day_id', '=', i['day2']), ('dist_transfer_kind', '=', 'sold_reverse')])
            van = env['dist.vehicle'].browse(i['van2'])
            product = env['product.product'].browse(i['product'])
            self.assertEqual((reverse.state, reverse.move_ids.product_uom_qty), ('draft', 2.0))
            self.assertEqual(van._dist_available_for_sale().get(product, 0.0), 4.0)   # 10 − 6 sold, nothing back yet


@tagged('post_install', '-at_install', 'dist_concurrency', 'dist_van_lock')
class TestCrossSellerConcurrency(TestStep4Concurrency):
    """DEC-112 in committed transactions: the seller's own collection and another distributor's collection by
    debt reference (SE-32) on the same pre-invoice, in both commit orders. Both take the pre-invoice row lock;
    the stale one fails with 40001 and its retry is refused against the fresh amount due."""

    test_cancel_then_stale_start_closing = test_start_closing_then_stale_cancel = None
    test_sale_against_start_closing = test_simultaneous_collections = None
    test_cancellation_then_stale_validation = test_validation_then_stale_cancellation = None

    def setUp(self):
        super().setUp()
        with self.registry.cursor() as cr:
            inv = self._env(cr)['dist.pre.invoice'].browse(self.ids_['inv'])
            self.ids_['ref'] = inv.dist_debt_ref
        self.assertTrue(self.ids_['ref'])

    def _own(self, env):
        i = self.ids_
        return env['dist.collection'].sudo()._dist_create_from_sync(env['dist.distributor.day'].browse(i['day2']), {
            'client_uuid': 'own-%s' % i['inv'], 'pre_invoice_id': i['inv'], 'amount': 3 * i['price'],
            'date_collected': fields.Datetime.now()})

    def _cross(self, env):
        i = self.ids_
        return env['dist.collection'].sudo()._dist_create_from_sync(env['dist.distributor.day'].browse(i['day']), {
            'client_uuid': 'cross-%s' % i['inv'], 'debt_ref': i['ref'], 'amount': 3 * i['price'],
            'date_collected': fields.Datetime.now()})

    def _due(self):
        with self.registry.cursor() as cr:
            env = self._env(cr)
            return env['dist.pre.invoice'].browse(self.ids_['inv']).amount_due,                 env['dist.collection'].search_count([('pre_invoice_id', '=', self.ids_['inv'])])

    def test_own_then_stale_cross(self):
        error, _r = self._race(lambda e: e['dist.pre.invoice'].browse(self.ids_['inv']).amount_due, self._own, self._cross)
        self.assertIn('COLLECTION_EXCEEDS_DUE', error)
        due, count = self._due()
        self.assertAlmostEqual(due, self.ids_['price'])
        self.assertEqual(count, 1)

    def test_cross_then_stale_own(self):
        error, _r = self._race(lambda e: e['dist.pre.invoice'].browse(self.ids_['inv']).amount_due, self._cross, self._own)
        self.assertIn('COLLECTION_EXCEEDS_DUE', error)
        due, count = self._due()
        self.assertAlmostEqual(due, self.ids_['price'])
        self.assertEqual(count, 1)
        with self.registry.cursor() as cr:
            col = self._env(cr)['dist.collection'].search([('pre_invoice_id', '=', self.ids_['inv'])])
            self.assertEqual(col.distributor_day_id.id, self.ids_['day'], "recorded on the collector's own day")


@tagged('post_install', '-at_install', 'dist_concurrency', 'dist_van_lock')
class TestStep5Concurrency(TestStep4Concurrency):
    """Assignment 19 Step 5 (DEC-109, SE-19/SE-20) in committed transactions: competing handover posts,
    competing later-collection posts on one collection, and W-08 against a later-collection post. The
    distributor-day versioned lock serializes them; the stale request fails with 40001 and its standard
    retry ends with the guard that now fails. Posting is patched on inside the proofs (release gate)."""

    # reuse the Step 4 committed fixture only; its proofs run once, in TestStep4Concurrency
    test_cancel_then_stale_start_closing = test_start_closing_then_stale_cancel = None
    test_sale_against_start_closing = test_simultaneous_collections = None
    test_cancellation_then_stale_validation = test_validation_then_stale_cancellation = None

    def setUp(self):
        super().setUp()
        from unittest.mock import patch
        from odoo.addons.dist_van_sales.models import account_payment
        patcher = patch.object(account_payment, 'DIST_PAYMENT_POSTING_ENABLED', True)
        patcher.start()
        self.addCleanup(patcher.stop)
        i = self.ids_
        with self.registry.cursor() as cr:
            env = self._env(cr)
            company = env['res.company'].browse(i['company'])
            # minimal accounting for the committed company (a chart load would replace its fixture tax)
            Account = env['account.account'].with_company(company)
            def account(code, kind, reconcile=False):
                return Account.create({'code': code, 'name': code, 'account_type': kind, 'reconcile': reconcile,
                                       'company_id': company.id})
            receivable = account('LIRCV', 'asset_receivable', True)
            company.account_journal_payment_debit_account_id = account('LIOUT', 'asset_current', True)
            env['account.journal'].with_company(company).create({
                'name': 'LI cash', 'type': 'cash', 'code': 'LICSH', 'company_id': company.id,
                'default_account_id': account('LICASH', 'asset_cash').id})
            company.dist_customer_id.with_company(company).property_account_receivable_id = receivable
            day = env['dist.distributor.day'].browse(i['day2'])
            csh = new_test_user(env, login='li_csh_%s' % i['company'], company_id=company.id, company_ids=[(6, 0, company.ids)],
                                groups='dist_van_sales.group_dist_cashier')
            csh.dist_allowed_warehouse_ids = [(6, 0, day.warehouse_id.ids)]
            col = env['dist.collection']._dist_create_from_sync(day, {
                'client_uuid': 'li-col-%s' % day.id, 'pre_invoice_id': i['inv'], 'amount': i['price'],
                'date_collected': fields.Datetime.now()})
            day.with_user(i['adm']).action_start_closing()
            Payment = env['account.payment'].with_user(csh).with_context(allowed_company_ids=company.ids)
            def payment(kind, amount, collections=None):
                context = day._dist_payment_defaults(kind)
                vals = Payment.with_context(**context).default_get(['journal_id'])
                vals['amount'] = amount
                if collections:
                    vals['dist_collection_ids'] = [(6, 0, collections.ids)]
                return Payment.with_context(**context).create(vals).id
            self.ids_.update({'csh': csh.id, 'col': col.id, 'x': payment('day_handover', 0.0), 'y': payment('day_handover', 0.0),
                              'l1': payment('later_collection', i['price'], col), 'l2': payment('later_collection', i['price'], col)})
            cr.commit()

    def _post(self, key):
        return lambda env: env['account.payment'].browse(self.ids_[key]).action_post()

    def _race_csh(self, first, second, user_a='csh', user_b='csh'):
        """A commits first; B read the day before A committed (both CSH unless stated)."""
        cr_a, cr_b = self.registry.cursor(), self.registry.cursor()
        try:
            env_b = self._env(cr_b, self.ids_[user_b])
            env_b(su=True)['dist.distributor.day'].browse(self.ids_['day2']).state       # B's snapshot
            first(self._env(cr_a, self.ids_[user_a]))
            cr_a.commit()
            with mute_logger('odoo.sql_db'), self.assertRaises(psycopg2.errors.SerializationFailure):
                second(env_b)
            cr_b.rollback()
            env_b.invalidate_all()
            with mute_logger('odoo.service.model', 'odoo.sql_db'):
                try:
                    retrying(lambda: second(env_b), env_b)
                    cr_b.commit()
                    return None
                except UserError as e:
                    cr_b.rollback()
                    return str(e)
        finally:
            self._close(cr_a, cr_b)

    def _states(self, *keys):
        with self.registry.cursor() as cr:
            env = self._env(cr)
            return tuple(env['account.payment'].browse(self.ids_[k]).state for k in keys)

    def test_two_handovers_same_day(self):
        """P-S5-4a: X posts and commits; the stale post of Y fails with 40001; its retry is refused by BR-26."""
        error = self._race_csh(self._post('x'), self._post('y'))
        self.assertIn('already has a posted cash handover', error)
        self.assertEqual(self._states('x', 'y'), ('posted', 'draft'))
        with self.registry.cursor() as cr:
            inv = self._env(cr)['dist.pre.invoice'].browse(self.ids_['inv'])
            self.assertEqual(inv.state, 'registered')

    def test_two_later_collection_posts(self):
        """P-S5-8: L1 posts and commits with collection C; the stale post of L2 with C fails with 40001; its
        retry is refused; C stays linked to L1 only."""
        error = self._race_csh(self._post('l1'), self._post('l2'))
        self.assertIn('already has a posted later-collection payment', error)
        with self.registry.cursor() as cr:
            col = self._env(cr)['dist.collection'].browse(self.ids_['col'])
            self.assertEqual((col.state, col.payment_id.id), ('registered', self.ids_['l1']))
        self.assertEqual(self._states('l1', 'l2'), ('posted', 'draft'))

    def test_w08_then_stale_post(self):
        """P-S5-9: W-08 cancels C and commits (collection-day lock, Q-S5-12); the stale post of L1 fails with
        40001; its retry is refused because C is cancelled; nothing is posted."""
        i = self.ids_
        def adm(env):
            env = env(user=i['adm'])
            env['dist.collection'].browse(i['col'])._dist_cancel(env['dist.cancel.reason'].browse(i['reason']), '')
        error = self._race_csh(adm, self._post('l1'))
        self.assertIn('is cancelled', error)
        self.assertEqual(self._states('l1'), ('draft',))

    def test_reset_then_stale_repost(self):
        """Assignment 20: L1 is posted and committed; then its reset commits while a post of L2 (same complete
        selection) was prepared on the older snapshot. The stale post fails with 40001; its retry finds the
        collection synced again and links it to L2 exactly once."""
        with self.registry.cursor() as cr:
            self._env(cr, self.ids_['csh'])['account.payment'].browse(self.ids_['l1']).action_post()
            cr.commit()
        reset = lambda env: env['account.payment'].browse(self.ids_['l1']).action_draft()
        error = self._race_csh(reset, self._post('l2'))
        self.assertIsNone(error)
        with self.registry.cursor() as cr:
            col = self._env(cr)['dist.collection'].browse(self.ids_['col'])
            self.assertEqual((col.state, col.payment_id.id), ('registered', self.ids_['l2']))
        self.assertEqual(self._states('l1', 'l2'), ('draft', 'posted'))

    # ------------------------------------------------------------------ assignment 21: L2 lock order
    def _commit_post(self, key):
        with self.registry.cursor() as cr:
            self._env(cr, self.ids_['csh'])['account.payment'].browse(self.ids_[key]).action_post()
            cr.commit()

    def _reset(self, key):
        return lambda env: env['account.payment'].browse(self.ids_[key]).action_draft()

    def _close_and_mark(self, env):
        """The L2 close prefix (company → BD), then the BD state change a released close would make (written
        through the module sentinel here, because close itself stays refused pending Q-S6-01)."""
        bd = env['dist.business.day'].browse(self.ids_['bd'])
        bd._dist_close_lock()
        bd._dist_system().write({'state': 'closed'})

    def _collection(self):
        with self.registry.cursor() as cr:
            col = self._env(cr)['dist.collection'].browse(self.ids_['col'])
            return col.state, col.payment_id.id

    def test_draft_edit_then_stale_post(self):
        """Overlapping draft edit: A empties L1's selection and commits; the stale post of L1 fails with 40001
        (same BD → day prefix); its retry is refused on the committed, empty selection."""
        edit = lambda env: env['account.payment'].browse(self.ids_['l1']).write({'dist_collection_ids': [(5,)], 'amount': 0.0})
        error = self._race_csh(edit, self._post('l1'))
        self.assertIn('at least one collection', error)
        self.assertEqual((self._states('l1'), self._collection()), (('draft',), ('synced', False)))

    def test_post_then_stale_draft_edit(self):
        """A posts L1 and commits; the stale draft edit of L1 fails with 40001; its retry is refused because
        the payment is no longer draft; the posted selection and link are unchanged."""
        edit = lambda env: env['account.payment'].browse(self.ids_['l1']).write({'dist_collection_ids': [(5,)], 'amount': 0.0})
        error = self._race_csh(self._post('l1'), edit)
        self.assertIn('only while it is draft', error)
        self.assertEqual(self._collection(), ('registered', self.ids_['l1']))

    def test_reversal_then_stale_close(self):
        """C6-1: the SE-20 reversal of L1 commits (it bumped the BD); the stale close fails with 40001 on the BD
        lock; its retry sees the collection synced again (what G4 would refuse, Q-S6-01)."""
        self._commit_post('l1')
        def close(env):
            self._close_and_mark(env)
            raise UserError('close sees %s' % (env['dist.collection'].browse(self.ids_['col']).state,))
        error = self._race_csh(self._reset('l1'), close, user_b='adm')
        self.assertIn('close sees synced', error)
        self.assertEqual(self._collection(), ('synced', False))

    def test_close_then_stale_reversal(self):
        """SM-10-G5 / C6-2: the close prefix commits a closed BD; the stale SE-20 reversal fails with 40001 on the BD
        lock; its retry is refused because the BD is closed; the collection stays registered on L1."""
        self._commit_post('l1')
        error = self._race_csh(self._close_and_mark, self._reset('l1'), user_a='adm')
        self.assertIn('is closed; use a correction document', error)
        self.assertEqual(self._collection(), ('registered', self.ids_['l1']))
        self.assertEqual(self._states('l1'), ('posted',))

    def test_reversal_holding_bd_blocks_close(self):
        """C6-4: a reversal that holds the BD lock (uncommitted) makes the close prefix wait on the BD row."""
        self._commit_post('l1')
        cr_a = self.registry.cursor()
        try:
            self._reset('l1')(self._env(cr_a, self.ids_['csh']))
            self._assert_blocked(lambda env: env(user=self.ids_['adm'])['dist.business.day'].browse(self.ids_['bd'])._dist_close_lock())
        finally:
            self._close(cr_a)
        self.assertEqual(self._collection(), ('registered', self.ids_['l1']))


@tagged('post_install', '-at_install', 'dist_concurrency', 'dist_van_lock')
class TestStep6CloseConcurrency(TestStep5Concurrency):
    """Assignment 21 / DEC-110 / L2: the real Business Day close (switch patched on) against an SE-20 reversal,
    in both commit orders, including a blocker in a warehouse the closing supervisor cannot read. G1…G3 are
    patched empty (FIXTURE-ONLY: the committed fixture's days are not posted); G4, SE-07 and the locks are real."""

    test_two_handovers_same_day = test_two_later_collection_posts = test_w08_then_stale_post = None
    test_reset_then_stale_repost = test_draft_edit_then_stale_post = test_post_then_stale_draft_edit = None
    test_reversal_then_stale_close = test_close_then_stale_reversal = test_reversal_holding_bd_blocks_close = None

    def setUp(self):
        super().setUp()
        from unittest.mock import patch
        from odoo.addons.dist_van_sales.models import day_so_service
        for patcher in (patch.object(day_so_service, 'DIST_BD_CLOSE_ENABLED', True),
                        patch.object(day_so_service.DistBusinessDay, '_dist_close_blockers_days', lambda bd: []),
                        patch.object(day_so_service.DistBusinessDay, '_dist_close_blockers_transfers', lambda bd: []),
                        patch.object(day_so_service.DistBusinessDay, '_dist_close_blockers_orders', lambda bd: [])):
            patcher.start()
            self.addCleanup(patcher.stop)
        i = self.ids_
        with self.registry.cursor() as cr:
            env = self._env(cr)
            company = env['res.company'].browse(i['company'])
            other = env['stock.warehouse'].create({'name': 'LI other %s' % i['company'], 'code': 'LO%s' % (i['company'] % 1000),
                                                   'company_id': company.id})
            sup = new_test_user(env, login='li_sup_other_%s' % i['company'], company_id=company.id,
                                company_ids=[(6, 0, company.ids)], groups='dist_van_sales.group_dist_supervisor')
            sup.dist_allowed_warehouse_ids = [(6, 0, other.ids)]
            self.ids_['sup_other'] = sup.id
            cr.commit()

    def _real_close(self, env):
        return env['dist.business.day'].browse(self.ids_['bd']).action_close()

    def _bd_state(self):
        with self.registry.cursor() as cr:
            return self._env(cr)['dist.business.day'].browse(self.ids_['bd']).state

    def test_reversal_then_stale_close_hidden_blocker(self):
        """C6-1 / C6-3: the reversal commits (collection synced again, BD bumped); the stale close by a supervisor
        of another warehouse fails with 40001; its retry is refused by G4 with only the generic hidden count."""
        self._commit_post('l1')
        error = self._race_csh(self._reset('l1'), self._real_close, user_b='sup_other')
        self.assertIn('1 further blockers are in warehouses you cannot access', error)
        with self.registry.cursor() as cr:
            col = self._env(cr)['dist.collection'].browse(self.ids_['col'])
            self.assertNotIn(col.name, error)
            self.assertNotIn(col.distributor_id.display_name, error)
        self.assertEqual((self._bd_state(), self._collection()), ('open', ('synced', False)))

    def test_reversal_then_stale_close_readable(self):
        """C6-1 for ADM: the retry names the unregistered collection."""
        self._commit_post('l1')
        error = self._race_csh(self._reset('l1'), self._real_close, user_b='adm')
        with self.registry.cursor() as cr:
            self.assertIn(self._env(cr)['dist.collection'].browse(self.ids_['col']).name, error)
        self.assertEqual(self._bd_state(), 'open')

    def test_close_then_stale_reversal(self):
        """C6-2: the real close commits (the collection is registered); the stale reversal fails with 40001 on the
        BD lock; its retry is refused because the BD is closed; the collection stays registered."""
        self._commit_post('l1')
        error = self._race_csh(self._real_close, self._reset('l1'), user_a='adm')
        self.assertIn('is closed; use a correction document', error)
        self.assertEqual((self._bd_state(), self._collection(), self._states('l1')),
                         ('closed', ('registered', self.ids_['l1']), ('posted',)))

    def test_close_with_unregistered_collection_refused(self):
        """G4 without a race: a synced collection blocks the real close; nothing is written."""
        with self.registry.cursor() as cr:
            with self.assertRaisesRegex(UserError, 'is not registered'):
                self._real_close(self._env(cr, self.ids_['adm']))
            cr.rollback()
        self.assertEqual(self._bd_state(), 'open')


@tagged('post_install', '-at_install', 'dist_concurrency', 'dist_van_lock')
class TestStep6CloseRealGuards(TestStep5Concurrency):
    """Assignment 22: the real Business Day close with **all four** SM-01-T02 guards active against an SE-20
    reversal, in both commit orders, in committed transactions. The committed fixture is brought to a closable
    state through the real workflows: day 1 (no sales) and day 2 (one credit sale with a collection) are closed,
    Stock done, Cleared and posted by Create Day SO; the Day SO is confirmed and delivered; the later-collection
    payment L1 is posted. Only the release switches are patched on."""

    test_two_handovers_same_day = test_two_later_collection_posts = test_w08_then_stale_post = None
    test_reset_then_stale_repost = test_draft_edit_then_stale_post = test_post_then_stale_draft_edit = None
    test_reversal_then_stale_close = test_close_then_stale_reversal = test_reversal_holding_bd_blocks_close = None

    def setUp(self):
        super().setUp()
        from unittest.mock import patch
        from odoo.addons.dist_van_sales.models import day_so_service
        patcher = patch.object(day_so_service, 'DIST_BD_CLOSE_ENABLED', True)
        patcher.start()
        self.addCleanup(patcher.stop)
        i = self.ids_
        with self.registry.cursor() as cr:
            env = self._env(cr, i['adm'])
            company = env['res.company'].browse(i['company'])
            Day = env['dist.distributor.day']
            day1, day2 = Day.browse(i['day']), Day.browse(i['day2'])
            load = env['stock.picking'].browse(i['load'])
            load.button_validate()
            day1.action_start_closing()
            for day in (day1, day2):
                sold = day._dist_sold_picking()
                if sold:
                    for move in sold.move_ids:
                        move.quantity = move.product_uom_qty
                    sold.move_ids.picked = True
                    sold.button_validate()
                day._dist_apply_stock_done(confirmed=True)
            assert (day1.state, day2.state) == ('cleared', 'cleared'), (day1.state, day2.state)
            env['dist.business.day'].browse(i['bd']).action_create_day_so()
            order = day2.sale_order_id
            order.action_confirm()
            delivery = order.picking_ids
            for move in delivery.move_ids:
                move.quantity = move.product_uom_qty
            delivery.move_ids.picked = True
            delivery.button_validate()
            env['account.payment'].with_user(i['csh']).browse(i['l1']).action_post()
            other = env(su=True)['stock.warehouse'].create({'name': 'LG other %s' % i['company'], 'code': 'LG%s' % (i['company'] % 1000),
                                                   'company_id': company.id})
            sup = new_test_user(env(su=True), login='li_sup_lg_%s' % i['company'], company_id=company.id,
                                company_ids=[(6, 0, company.ids)], groups='dist_van_sales.group_dist_supervisor')
            sup.dist_allowed_warehouse_ids = [(6, 0, other.ids)]
            self.ids_.update({'sup_other': sup.id, 'order': order.id})
            assert (day1.state, day2.state, order.state, delivery.state) == ('posted', 'posted', 'sale', 'done')
            cr.commit()

    def _real_close(self, env):
        return env['dist.business.day'].browse(self.ids_['bd']).action_close()

    def _bd_state(self):
        with self.registry.cursor() as cr:
            return self._env(cr)['dist.business.day'].browse(self.ids_['bd']).state

    def _blocker_lines(self, error):
        return [l for l in error.splitlines() if l.startswith('- ')]

    def test_reversal_first_then_close_readable(self):
        """Reversal of L1 commits (collection synced again, BD bumped); the stale real close by ADM fails with 40001;
        its retry is refused by G4 only, naming the collection; G1–G3 pass."""
        error = self._race_csh(self._reset('l1'), self._real_close, user_b='adm')
        with self.registry.cursor() as cr:
            name = self._env(cr)['dist.collection'].browse(self.ids_['col']).name
        self.assertEqual(len(self._blocker_lines(error)), 1, error)
        self.assertIn('Collection %s' % name, error)
        self.assertEqual((self._bd_state(), self._collection()), ('open', ('synced', False)))

    def test_reversal_first_then_close_hidden(self):
        """Same order for a supervisor of another warehouse: the retry reports only the generic hidden count."""
        error = self._race_csh(self._reset('l1'), self._real_close, user_b='sup_other')
        with self.registry.cursor() as cr:
            env = self._env(cr)
            col = env['dist.collection'].browse(self.ids_['col'])
            secrets = (col.name, col.distributor_id.display_name, env['dist.distributor.day'].browse(self.ids_['day2']).name)
        self.assertIn('1 further blockers are in warehouses you cannot access', error)
        self.assertEqual(self._blocker_lines(error), ['- 1 further blockers are in warehouses you cannot access.'])
        for secret in secrets:
            self.assertNotIn(secret, error)
        self.assertEqual(self._bd_state(), 'open')

    def test_close_first_then_stale_reversal(self):
        """The real close (all guards pass) commits; the stale reversal of L1 fails with 40001 on the BD lock; its
        retry is refused because the BD is closed; the collection stays registered on L1."""
        error = self._race_csh(self._real_close, self._reset('l1'), user_a='adm')
        self.assertIn('is closed; use a correction document', error)
        self.assertEqual((self._bd_state(), self._collection(), self._states('l1')),
                         ('closed', ('registered', self.ids_['l1']), ('posted',)))

    def test_close_hidden_supervisor_succeeds_when_clear(self):
        """With every blocker resolved, a supervisor of another warehouse closes: the elevated read finds nothing,
        so nothing is hidden or reported."""
        with self.registry.cursor() as cr:
            self._real_close(self._env(cr, self.ids_['sup_other']))
            cr.commit()
        self.assertEqual(self._bd_state(), 'closed')
