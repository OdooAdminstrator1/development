import os
from unittest.mock import patch

import odoo
from odoo.tests import HttpCase, tagged
from odoo.tests.common import ChromeBrowser, new_test_user

ADM = 'dist_van_sales.group_dist_admin'
SCREEN_DIR = '/mnt/logs/screenshots'  # IMPLEMENTATION/evidence/environment/logs/screenshots on the host


@tagged('post_install', '-at_install')
class TestUiForms(HttpCase):
    """L-VIEW-18, FR-SET-01, FR-SET-03, NFR-L10N-01 (supervisor review 09): the actual settings
    and warehouse-configuration form workflows in English and Arabic, with a screenshot of the
    final state of each tour for visual review (layout / RTL)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        env['res.lang']._activate_lang('ar_001')
        env['ir.module.module']._load_module_terms(['base', 'web', 'stock', 'dist_van_sales'], ['ar_001'], overwrite=True)
        cls.adm = new_test_user(env, login='dist_adm_ui', groups=ADM)
        cls.wh = env['stock.warehouse'].create({'name': 'Dist UI WH', 'code': 'DUI'})
        cls.root = env.ref('dist_van_sales.menu_dist_root')

    def _tour(self, tour, lang, url=None, shot=None):
        self.adm.lang = lang
        url = url or '/web#action=dist_van_sales.action_dist_warehouse_config&menu_id=%s' % self.root.id
        original = ChromeBrowser._wait_code_ok
        test = self

        def wait_and_shoot(browser, *args, **kwargs):
            res = original(browser, *args, **kwargs)
            if shot:
                # main thread, browser still open: capture the final state of the tour
                browser.take_screenshot(prefix='%s_%s_' % (shot, lang))
            return res

        if os.path.isdir('/mnt/logs'):
            os.makedirs(SCREEN_DIR, exist_ok=True)
        # success and failure screenshots both go to the evidence folder
        with patch.object(ChromeBrowser, '_wait_code_ok', wait_and_shoot),                 patch.dict(odoo.tools.config.options, {'screenshots': SCREEN_DIR}):
            test.start_tour(url, tour, login='dist_adm_ui')

    def _config(self, initialize=False):
        cfg = self.env['dist.warehouse.config'].create({'warehouse_id': self.wh.id})
        if initialize:
            cfg.with_user(self.adm).action_initialize()
        return cfg

    def _form_url(self, cfg):
        return '/web#id=%s&model=dist.warehouse.config&view_type=form&action=dist_van_sales.action_dist_warehouse_config&menu_id=%s' % (cfg.id, self.root.id)

    def _check_saved_settings(self):
        self.env.invalidate_all()
        self.assertEqual((self.env.company.dist_max_open_days, self.env.company.dist_unsynced_warning_hours), (5, 24))

    # ---------------------------------------------------------------- English
    def test_settings_save_en(self):
        """FR-SET-01: ADM edits and saves the settings screen; reopened screen shows the value."""
        self._tour('dist_settings_save', 'en_US', shot='settings_saved')
        self._check_saved_settings()

    def test_settings_error_en(self):
        """FR-SET-06 / SET-G-05: an invalid value shows the validation error."""
        self._tour('dist_settings_error', 'en_US', shot='settings_error')
        self.env.invalidate_all()
        self.assertEqual(self.env.company.dist_max_open_days, 3)

    def test_config_create_en(self):
        """FR-SET-02: create and save an uninitialized configuration; Initialize is offered."""
        self._tour('dist_config_create', 'en_US', shot='config_new')
        cfg = self.env['dist.warehouse.config'].search([('warehouse_id', '=', self.wh.id)])
        self.assertTrue(cfg)
        self.assertFalse(cfg.is_initialized)

    def test_config_initialize_en(self):
        """FR-SET-03: Initialize from the form, reopen: fields filled, button gone."""
        cfg = self._config()
        self._tour('dist_config_initialize', 'en_US', url=self._form_url(cfg), shot='config_initialized')
        self.assertTrue(cfg.is_initialized)

    def test_config_problem_en(self):
        """RV-S1-02: an inconsistent configuration shows the problem banner."""
        cfg = self._config(initialize=True)
        cfg.delivery_picking_type_id.sudo().default_location_src_id = self.wh.lot_stock_id
        self._tour('dist_config_problem', 'en_US', url=self._form_url(cfg), shot='config_problem')

    # ---------------------------------------------------------------- Arabic
    def test_settings_save_ar(self):
        self._tour('dist_settings_save', 'ar_001', shot='settings_saved')
        self._check_saved_settings()

    def test_settings_error_ar(self):
        self._tour('dist_settings_error', 'ar_001', shot='settings_error')

    def test_config_create_ar(self):
        self._tour('dist_config_create', 'ar_001', shot='config_new')
        self.assertTrue(self.env['dist.warehouse.config'].search([('warehouse_id', '=', self.wh.id)]))

    def test_config_initialize_ar(self):
        cfg = self._config()
        self._tour('dist_config_initialize', 'ar_001', url=self._form_url(cfg), shot='config_initialized')
        self.assertTrue(cfg.is_initialized)

    def test_config_problem_ar(self):
        cfg = self._config(initialize=True)
        cfg.delivery_picking_type_id.sudo().default_location_src_id = self.wh.lot_stock_id
        self._tour('dist_config_problem', 'ar_001', url=self._form_url(cfg), shot='config_problem')
