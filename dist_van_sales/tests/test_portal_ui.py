import json

from odoo.exceptions import AccessError
from odoo.tests import HttpCase, tagged
from odoo.tests.common import new_test_user

ADM = 'dist_van_sales.group_dist_admin'
DST = 'dist_van_sales.group_dist_distributor'

UI_CHECK = """
const want = %s;
const deadline = Date.now() + 30000;
(function check() {
    const bc = document.querySelector('.o_breadcrumb');
    const brand = document.querySelector('.o_menu_brand');
    const text = (bc ? bc.textContent : '') + ' | ' + (brand ? brand.textContent : '');
    if (want.every((w) => text.includes(w))) {
        console.log('test successful');
    } else if (Date.now() > deadline) {
        console.error('expected UI text not found: ' + JSON.stringify(want) + ' in ' + text);
    } else {
        setTimeout(check, 250);
    }
})();
"""


@tagged('post_install', '-at_install')
class TestPortalAndUi(HttpCase):
    """FR-SEC-03, SEC-R4 (backend part), NFR-L10N-01 / FR-UI (EN and AR UI of Step-1 screens)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.dst = new_test_user(cls.env, login='dist_dst_http', groups='base.group_portal,' + DST)
        cls.adm = new_test_user(cls.env, login='dist_adm_http', groups=ADM)
        cls.root = cls.env.ref('dist_van_sales.menu_dist_root')

    def test_distributor_has_no_backend(self):
        """FR-SEC-03: no base.group_user, /web redirects to /my, no Distribution menu, no M-11 access."""
        self.assertTrue(self.dst.share)
        self.assertFalse(self.dst.has_group('base.group_user'))
        self.assertNotIn(self.root.id, self.env['ir.ui.menu'].with_user(self.dst).sudo()._visible_menu_ids())
        with self.assertRaises(AccessError):
            self.env['dist.warehouse.config'].with_user(self.dst).search([])
        self.authenticate('dist_dst_http', 'dist_dst_http')
        response = self.url_open('/web')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.url.split('?')[0].endswith('/my'), response.url)

    def _open_config(self, want):
        url = '/web#action=dist_van_sales.action_dist_warehouse_config&menu_id=%s' % self.root.id
        self.browser_js(url, UI_CHECK % json.dumps(want), login='dist_adm_http')

    def test_ui_english(self):
        """Step-1 screen in English: app menu and Warehouse Configuration list render without JS errors."""
        self.adm.lang = 'en_US'
        self._open_config(['Warehouse Configuration', 'Distribution'])

    def test_ui_arabic(self):
        """NFR-L10N-01: the same screen in Arabic (translations from i18n/ar.po)."""
        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module']._load_module_terms(['dist_van_sales'], ['ar_001'], overwrite=True)
        self.adm.lang = 'ar_001'
        self._open_config(['إعدادات المستودعات', 'التوزيع'])
