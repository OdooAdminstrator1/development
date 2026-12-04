"""Step 8 / assignment 22+ browser flows in English and Arabic (FR-UI-01, RPT-01, FR-MON-01/03, FR-RET-06)."""
from odoo.tests import tagged

from .test_ui_operations import _UiOpsBase


@tagged('post_install', '-at_install')
class TestUiStep8(_UiOpsBase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        region = cls.vans['a'][1].region_id
        cls.retailer = env['dist.retailer'].create({'name': 'UI Reject', 'shop_name': 'UI Reject Shop', 'phone': '0955000111',
                                                    'region_id': region.id})
        cls.retailer._dist_system().write({'approval_state': 'to_approve'})       # FIXTURE-ONLY (app proposal, Step 7)

    def test_report_daily_en(self):
        self._tour('dist_report_daily', 'en_US', 'action_dist_report_daily_stock', 'report_daily')

    def test_report_daily_ar(self):
        self._tour('dist_report_daily', 'ar_001', 'action_dist_report_daily_stock', 'report_daily')

    def test_monitoring_en(self):
        self._tour('dist_monitoring', 'en_US', 'action_dist_monitoring', 'monitoring')

    def test_monitoring_ar(self):
        self._tour('dist_monitoring', 'ar_001', 'action_dist_monitoring', 'monitoring')

    def test_retailer_reject_en(self):
        self._tour('dist_retailer_reject', 'en_US', 'action_dist_retailer', 'retailer_reject', res_id=self.retailer.id)
        self.assertEqual((self.retailer.approval_state, self.retailer.active), ('rejected', False))

    def test_retailer_reject_ar(self):
        self._tour('dist_retailer_reject', 'ar_001', 'action_dist_retailer', 'retailer_reject', res_id=self.retailer.id)
        self.assertEqual((self.retailer.approval_state, self.retailer.active), ('rejected', False))
