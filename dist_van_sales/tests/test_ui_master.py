import os
from unittest.mock import patch

import odoo
from odoo.tests import HttpCase, tagged
from odoo.tests.common import ChromeBrowser, new_test_user

ADM = 'dist_van_sales.group_dist_admin'
SCREEN_DIR = '/mnt/logs/screenshots'


@tagged('post_install', '-at_install')
class TestUiMasterData(HttpCase):
    """L-VIEW-11…17, L-MENU-17…23 (Step-2 screens), NFR-L10N-01: master data workflows in English and
    Arabic in headless Chrome, with a screenshot of each final state for visual review."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        env['res.lang']._activate_lang('ar_001')
        env['ir.module.module']._load_module_terms(['base', 'web', 'stock', 'product', 'dist_van_sales'], ['ar_001'], overwrite=True)
        cls.adm = new_test_user(env, login='dist_ui_adm', groups=ADM + ',base.group_erp_manager,base.group_partner_manager')
        company = env.company
        company.dist_pricelist_id = env['product.pricelist'].create({'name': 'UI PL'})
        cls.wh = env['stock.warehouse'].create({'name': 'Dist UI WH', 'code': 'DUI'})
        cfg = env['dist.warehouse.config'].create({'warehouse_id': cls.wh.id})
        cfg.with_user(cls.adm).action_initialize()
        cls.wh_second = env['stock.warehouse'].create({'name': 'Dist UI Second', 'code': 'DU2'})
        env['dist.warehouse.config'].create({'warehouse_id': cls.wh_second.id})  # not initialized
        juice = env['product.product'].create({'name': 'UI Juice', 'type': 'product', 'dist_sold_by_distributors': True})
        env['product.packaging'].create({'name': 'Carton', 'product_id': juice.id, 'qty': 24})
        cls.tpl = env['dist.load.template'].create({'name': 'UI template', 'line_ids': [(0, 0, {'product_id': juice.id, 'quantity': 1})]})
        cls.region = env['dist.region'].create({'name': 'Region UI', 'code': 'RUI'})
        env['dist.retailer']._dist_system().create({'name': 'UI Existing', 'shop_name': 'UI Existing', 'phone': '0955123456',
                                                    'region_id': cls.region.id})
        wiz = env['dist.distributor.account.wizard'].with_user(cls.adm).create(
            {'name': 'UI Dist', 'login': 'ui_dist_fixture', 'password': 'Initial1', 'region_id': cls.region.id})
        dist = env['dist.distributor'].browse(wiz.action_create_account()['res_id'])
        cls.device = env['dist.device'].sudo().create({'distributor_id': dist.id, 'device_uid': 'UI-DEV', 'model': 'UI Phone'})  # FIXTURE-ONLY
        cls.root = env.ref('dist_van_sales.menu_dist_root')

    def _tour(self, tour, lang, action, shot, res_id=None):
        self.adm.lang = lang
        url = '/web#action=dist_van_sales.%s&menu_id=%s' % (action, self.root.id)
        if res_id:
            url += '&id=%s&view_type=form' % res_id
        original = ChromeBrowser._wait_code_ok

        def wait_and_shoot(browser, *args, **kwargs):
            res = original(browser, *args, **kwargs)
            browser.take_screenshot(prefix='s2_%s_%s_' % (shot, lang))
            return res

        if os.path.isdir('/mnt/logs'):
            os.makedirs(SCREEN_DIR, exist_ok=True)
        with patch.object(ChromeBrowser, '_wait_code_ok', wait_and_shoot), \
                patch.dict(odoo.tools.config.options, {'screenshots': SCREEN_DIR}):
            self.start_tour(url, tour, login='dist_ui_adm')

    # one test per flow and language
    def test_region_en(self):
        self._tour('dist_region_create', 'en_US', 'action_dist_region', 'region')
        self.assertTrue(self.env['dist.region'].search([('code', '=', 'NUI')]))

    def test_region_ar(self):
        self._tour('dist_region_create', 'ar_001', 'action_dist_region', 'region')

    def test_w07_en(self):
        self._tour('dist_w07_create', 'en_US', 'action_dist_distributor_new', 'w07')
        dist = self.env['dist.distributor'].search([('user_id.login', '=', 'ui_distributor')])
        self.assertEqual(dist.account_state, 'new')
        self.assertTrue(dist.user_id.share)

    def test_w07_ar(self):
        self._tour('dist_w07_create', 'ar_001', 'action_dist_distributor_new', 'w07')

    def test_vehicle_en(self):
        self._tour('dist_vehicle_create', 'en_US', 'action_dist_vehicle', 'vehicle')
        self.assertEqual(self.env['dist.vehicle'].search([('plate_number', '=', 'UI-123')]).location_id.name, 'UI-123')

    def test_vehicle_ar(self):
        self._tour('dist_vehicle_create', 'ar_001', 'action_dist_vehicle', 'vehicle')

    def test_vehicle_not_ready_en(self):
        self._tour('dist_vehicle_not_ready', 'en_US', 'action_dist_vehicle', 'vehicle_not_ready')
        self.assertFalse(self.env['dist.vehicle'].search([('plate_number', '=', 'UI-456')]))

    def test_vehicle_not_ready_ar(self):
        self._tour('dist_vehicle_not_ready', 'ar_001', 'action_dist_vehicle', 'vehicle_not_ready')

    def test_template_en(self):
        self._tour('dist_template_carton', 'en_US', 'action_dist_load_template', 'template')

    def test_template_ar(self):
        self._tour('dist_template_carton', 'ar_001', 'action_dist_load_template', 'template')

    def test_retailer_en(self):
        self._tour('dist_retailer_duplicate', 'en_US', 'action_dist_retailer', 'retailer')

    def test_retailer_ar(self):
        self._tour('dist_retailer_duplicate', 'ar_001', 'action_dist_retailer', 'retailer')

    def test_device_en(self):
        self._tour('dist_device_approve_block', 'en_US', 'action_dist_device', 'device', res_id=self.device.id)
        self.assertEqual((self.device.state, self.device.block_reason), ('blocked', 'Lost'))

    def test_device_ar(self):
        self._tour('dist_device_approve_block', 'ar_001', 'action_dist_device', 'device', res_id=self.device.id)
