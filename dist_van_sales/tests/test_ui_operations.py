import os
from unittest.mock import patch

import odoo
from odoo.tests import HttpCase, tagged
from odoo.tests.common import ChromeBrowser, new_test_user

ADM = 'dist_van_sales.group_dist_admin'
SCREEN_DIR = '/mnt/logs/screenshots'


class _UiOpsBase(HttpCase):
    """Shared fixture: complete BD settings, an initialized warehouse with two assigned vans
    (UI-VAN with 3 units, UI-VAN-B empty), a second initialized warehouse, a scrap reason."""

    open_bd = True

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        env['res.lang']._activate_lang('ar_001')
        env['ir.module.module']._load_module_terms(['base', 'web', 'stock', 'product', 'mail', 'dist_van_sales'],
                                                   ['ar_001'], overwrite=True)
        cls.adm = new_test_user(env, login='dist_ui_ops_adm', tz='UTC',
                                groups=ADM + ',base.group_erp_manager,base.group_partner_manager')
        company = env.company
        if not company.country_id:
            company.country_id = env.ref('base.sy')
        group = env['account.tax.group'].create({'name': 'UI ops', 'company_id': company.id,
                                                 'country_id': company.account_fiscal_country_id.id})
        company.write({
            'dist_pricelist_id': env['product.pricelist'].create({'name': 'UI ops PL'}).id,
            'dist_customer_id': env['res.partner'].create({'name': 'UI Distribution Customer'}).id,
            'dist_sales_tax_id': env['account.tax'].create({'name': 'UI ops tax', 'amount': 10, 'price_include': True,
                                                            'type_tax_use': 'sale', 'tax_group_id': group.id,
                                                            'country_id': company.account_fiscal_country_id.id}).id})
        cls.wh = env['stock.warehouse'].create({'name': 'Dist UI Ops', 'code': 'DUO'})
        env['dist.warehouse.config'].create({'warehouse_id': cls.wh.id}).with_user(cls.adm).action_initialize()
        cls.wh2 = env['stock.warehouse'].create({'name': 'Dist UI Ops Second', 'code': 'DUP'})
        env['dist.warehouse.config'].create({'warehouse_id': cls.wh2.id}).with_user(cls.adm).action_initialize()
        water = env['product.product'].create({'name': 'UI Water', 'type': 'product', 'dist_sold_by_distributors': True})
        tpl = env['dist.load.template'].create({'name': 'UI ops template', 'line_ids': [(0, 0, {'product_id': water.id, 'quantity': 10})]})
        region = env['dist.region'].create({'name': 'Region UI ops', 'code': 'RUO'})
        Vehicle = env['dist.vehicle'].with_user(cls.adm)
        History = env['dist.assignment.history'].with_user(cls.adm)
        cls.vans = {}
        for key, plate, login in (('a', 'UI-VAN', 'ui_ops_d_a'), ('b', 'UI-VAN-B', 'ui_ops_d_b')):
            wiz = env['dist.distributor.account.wizard'].with_user(cls.adm).create(
                {'name': 'UI ops %s' % key, 'login': login, 'password': 'Initial1', 'region_id': region.id})
            dist = env['dist.distributor'].browse(wiz.action_create_account()['res_id'])
            van = Vehicle.create({'name': 'UI Van %s' % key.upper(), 'plate_number': plate, 'home_warehouse_id': cls.wh.id,
                                  'default_template_id': tpl.id})
            van._dist_system().write({'distributor_id': dist.id})  # FIXTURE-ONLY (initial assignment)
            History._dist_record_assignment(dist, 'vehicle', vehicle=van, handover_mode='zero_stock')
            cls.vans[key] = (van, dist)
        env['stock.quant']._update_available_quantity(water, cls.vans['a'][0].location_id, 3)
        env['dist.scrap.reason'].create({'name': 'UI Broken', 'code': 'UIB'})
        cls.root = env.ref('dist_van_sales.menu_dist_root')
        if cls.open_bd:
            cls.bd = env['dist.business.day'].browse(env['dist.business.day'].with_user(cls.adm).action_open_today()['res_id'])
            cls.day = env['dist.distributor.day'].with_user(cls.adm).create(
                {'business_day_id': cls.bd.id, 'distributor_id': cls.vans['a'][1].id})

    def _tour(self, tour, lang, action, shot, res_id=None):
        self.adm.lang = lang
        url = '/web#action=dist_van_sales.%s&menu_id=%s' % (action, self.root.id)
        if res_id:
            url += '&id=%s&view_type=form' % res_id
        original = ChromeBrowser._wait_code_ok

        def wait_and_shoot(browser, *args, **kwargs):
            res = original(browser, *args, **kwargs)
            browser.take_screenshot(prefix='s3_%s_%s_' % (shot, lang))
            return res

        if os.path.isdir('/mnt/logs'):
            os.makedirs(SCREEN_DIR, exist_ok=True)
        with patch.object(ChromeBrowser, '_wait_code_ok', wait_and_shoot), \
                patch.dict(odoo.tools.config.options, {'screenshots': SCREEN_DIR}):
            self.start_tour(url, tour, login='dist_ui_ops_adm')


@tagged('post_install', '-at_install')
class TestUiBusinessDayOpen(_UiOpsBase):
    """FR-BD-01 / L-MENU: Open Today's Business Day from the menu action (EN/AR)."""
    open_bd = False

    def test_bd_open_en(self):
        self._tour('dist_bd_open', 'en_US', 'action_dist_open_today', 'bd_open')
        self.assertEqual(self.env['dist.business.day'].search_count([('state', '=', 'open'), ('company_id', '=', self.env.company.id)]), 1)

    def test_bd_open_ar(self):
        self._tour('dist_bd_open', 'ar_001', 'action_dist_open_today', 'bd_open')


@tagged('post_install', '-at_install')
class TestUiOperations(_UiOpsBase):
    """W-01 top-up, Report damaged/lost, W-02 unassignment, home-warehouse refusal (EN/AR)."""

    def _check_topup(self):
        picking = self.env['stock.picking'].search([('dist_transfer_kind', '=', 'load'),
                                                    ('location_dest_id', '=', self.vans['a'][0].location_id.id)])
        self.assertEqual((len(picking), picking.state, picking.move_ids.product_uom_qty), (1, 'draft', 7.0))

    def test_topup_en(self):
        self._tour('dist_topup', 'en_US', 'action_dist_vehicle', 'topup', res_id=self.vans['a'][0].id)
        self._check_topup()

    def test_topup_ar(self):
        self._tour('dist_topup', 'ar_001', 'action_dist_vehicle', 'topup', res_id=self.vans['a'][0].id)
        self._check_topup()

    def _check_damaged(self):
        scrap = self.env['stock.scrap'].search([('dist_distributor_day_id', '=', self.day.id)])
        self.assertEqual((len(scrap), scrap.state, scrap.location_id, scrap.dist_business_day_id),
                         (1, 'draft', self.vans['a'][0].location_id, self.bd))
        self.assertTrue(scrap.dist_scrap_reason_ids)

    def test_damaged_en(self):
        self.day.with_user(self.adm).action_start_closing()   # DEC-108: Closing or Pending only
        self._tour('dist_damaged_report', 'en_US', 'action_dist_distributor_day', 'damaged', res_id=self.day.id)
        self._check_damaged()

    def test_damaged_ar(self):
        self.day.with_user(self.adm).action_start_closing()   # DEC-108: Closing or Pending only
        self._tour('dist_damaged_report', 'ar_001', 'action_dist_distributor_day', 'damaged', res_id=self.day.id)
        self._check_damaged()

    def _check_unassigned(self):
        van, dist = self.vans['b']
        self.assertFalse(van.distributor_id)
        rows = self.env['dist.assignment.history'].search([('vehicle_id', '=', van.id)])
        self.assertEqual((len(rows), bool(rows.date_to)), (1, True))

    def test_w02_unassign_en(self):
        self._tour('dist_w02_unassign', 'en_US', 'action_dist_vehicle', 'w02', res_id=self.vans['b'][0].id)
        self._check_unassigned()
        self.assertTrue(any('Unassigned from' in (m.body or '') for m in self.vans['b'][0].message_ids))

    def test_w02_unassign_ar(self):
        self._tour('dist_w02_unassign', 'ar_001', 'action_dist_vehicle', 'w02', res_id=self.vans['b'][0].id)
        self._check_unassigned()

    def test_home_warehouse_refused_en(self):
        self._tour('dist_home_warehouse_refused', 'en_US', 'action_dist_vehicle', 'homewh', res_id=self.vans['a'][0].id)
        self.assertEqual(self.vans['a'][0].home_warehouse_id, self.wh)

    def test_home_warehouse_refused_ar(self):
        self._tour('dist_home_warehouse_refused', 'ar_001', 'action_dist_vehicle', 'homewh', res_id=self.vans['a'][0].id)
        self.assertEqual(self.vans['a'][0].home_warehouse_id, self.wh)


@tagged('post_install', '-at_install')
class TestUiVanCount(_UiOpsBase):
    """Assignment 16: both count entry points through the normal UI (gate enabled in this test
    only): keeper/ADM warehouse count via the standard Physical Inventory, W-02 handover count."""

    def setUp(self):
        super().setUp()
        from unittest.mock import patch as _patch
        from odoo.addons.dist_van_sales.models import van_count as se06
        gate = _patch.object(se06, 'VAN_COUNT_APPLY_ENABLED', True)
        gate.start()
        self.addCleanup(gate.stop)

    def _inventory_moves(self, van):
        return self.env['stock.move'].search([('is_inventory', '=', True), ('location_id', '=', van.location_id.id)])

    def _check_count(self):
        van = self.vans['a'][0]
        moves = self._inventory_moves(van)
        self.assertEqual((len(moves), moves.product_uom_qty, moves.create_uid), (1, 1.0, self.adm))
        self.assertEqual(sum(self.env['stock.quant'].search([('location_id', '=', van.location_id.id)]).mapped('quantity')), 2.0)

    def test_warehouse_count_en(self):
        self._tour('dist_warehouse_count', 'en_US', 'action_dist_vehicle', 'count', res_id=self.vans['a'][0].id)
        self._check_count()

    def test_warehouse_count_ar(self):
        self._tour('dist_warehouse_count', 'ar_001', 'action_dist_vehicle', 'count', res_id=self.vans['a'][0].id)
        self._check_count()

    def _check_handover(self):
        van, old = self.vans['a']
        moves = self._inventory_moves(van)
        row = self.env['dist.assignment.history'].search([('vehicle_id', '=', van.id)])
        self.assertEqual((len(moves), moves.product_uom_qty, moves.create_uid), (1, 2.0, self.adm))
        self.assertFalse(van.distributor_id)                    # unassigned with a handover count
        self.assertTrue(all(row.mapped('date_to')))
        self.assertTrue(any(moves.reference in (m.body or '') for m in van.message_ids))

    def test_handover_count_en(self):
        self.day._dist_system().unlink()  # FIXTURE: no open day for A (FR-VEH-06)
        self._tour('dist_handover_count', 'en_US', 'action_dist_vehicle', 'handover', res_id=self.vans['a'][0].id)
        self._check_handover()

    def test_handover_count_ar(self):
        self.day._dist_system().unlink()
        self._tour('dist_handover_count', 'ar_001', 'action_dist_vehicle', 'handover', res_id=self.vans['a'][0].id)
        self._check_handover()
