from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged('post_install', '-at_install')
class TestInstall(TransactionCase):
    """DEP-01, NFR-PLT-01 (Community install), L-PARAM-*, L-SEQ-*, L-DATA-01/03/04/06, L-MENU root."""

    def test_manifest_and_dependencies(self):
        """NFR-PLT-02 / DEP-01 / Part 16 §16.1: version, license, application, exact depends."""
        mod = self.env['ir.module.module'].search([('name', '=', 'dist_van_sales')])
        self.assertEqual(mod.state, 'installed')
        self.assertEqual(mod.latest_version, '17.0.1.16.3')
        self.assertEqual(mod.license, 'OPL-1')
        self.assertTrue(mod.application)
        self.assertEqual(set(mod.dependencies_id.mapped('name')),
                         {'mail', 'resource', 'product', 'uom', 'stock', 'sale_management', 'sale_stock', 'account'})

    def test_community_edition(self):
        """NFR-PLT-01 / DEC-100: the run is on Community (no Enterprise web client installed)."""
        enterprise = self.env['ir.module.module'].search([('name', '=', 'web_enterprise'), ('state', '=', 'installed')])
        self.assertFalse(enterprise)

    def test_system_parameters(self):
        """L-PARAM-map_tile_url, L-PARAM-api_page_size, L-PARAM-api_min_app_version (§7.3)."""
        icp = self.env['ir.config_parameter'].sudo()
        self.assertEqual(icp.get_param('dist_van_sales.map_tile_url'), 'https://tile.openstreetmap.org/{z}/{x}/{y}.png')
        self.assertEqual(icp.get_param('dist_van_sales.api_page_size'), '500')
        self.assertEqual(icp.get_param('dist_van_sales.api_min_app_version'), '1.0.0')

    def test_sequences(self):
        """L-SEQ-* / L-DATA-03: codes, prefixes, padding, yearly ranges for PI/COL."""
        expected = {
            'seq_dist_retailer': ('dist.retailer', 'RT-', 5, False),
            'seq_dist_distributor': ('dist.distributor', 'D-', 3, False),
            'seq_dist_pre_invoice': ('dist.pre.invoice', False, 5, True),
            'seq_dist_collection': ('dist.collection', False, 5, True),
        }
        for xid, (code, prefix, padding, date_range) in expected.items():
            seq = self.env.ref('dist_van_sales.%s' % xid)
            self.assertEqual((seq.code, seq.prefix or False, seq.padding, seq.use_date_range),
                             (code, prefix, padding, date_range), xid)
            self.assertFalse(seq.company_id, 'shared counter (Part 03)')
        self.assertEqual(self.env['ir.sequence'].next_by_code('dist.retailer')[:3], 'RT-')

    def test_activity_type(self):
        """L-DATA-04: activity type "Distribution"."""
        act = self.env.ref('dist_van_sales.mail_act_distribution')
        self.assertEqual(act.with_context(lang='en_US').name, 'Distribution')

    def test_root_menu(self):
        """L-MENU root (§9.1): Distribution root visible to group_dist_read; Configuration ADM."""
        root = self.env.ref('dist_van_sales.menu_dist_root')
        self.assertEqual(root.groups_id, self.env.ref('dist_van_sales.group_dist_read'))
        adm = self.env.ref('dist_van_sales.group_dist_admin')
        for xid in ('menu_dist_configuration', 'menu_dist_settings', 'menu_dist_warehouse_config'):
            self.assertEqual(self.env.ref('dist_van_sales.%s' % xid).groups_id, adm, xid)


@tagged('post_install', '-at_install')
class TestReleaseSwitch(TransactionCase):
    """Records the build's van count release switch in the test log (the default build ships it off;
    the count-enabled candidate of assignment 18 is the same code with it on)."""

    def test_release_switch_reported(self):
        import logging
        from odoo.addons.dist_van_sales.models import van_count
        from odoo.addons.dist_van_sales.models import account_payment
        logging.getLogger(__name__).info('VAN_COUNT_APPLY_ENABLED = %s', van_count.VAN_COUNT_APPLY_ENABLED)
        logging.getLogger(__name__).info('DIST_PAYMENT_POSTING_ENABLED = %s', account_payment.DIST_PAYMENT_POSTING_ENABLED)
        self.assertIsInstance(van_count.VAN_COUNT_APPLY_ENABLED, bool)
        self.assertIsInstance(account_payment.DIST_PAYMENT_POSTING_ENABLED, bool)
