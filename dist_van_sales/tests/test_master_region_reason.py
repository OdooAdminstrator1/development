from psycopg2 import IntegrityError

from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from odoo.tools import mute_logger

from .common import DistMasterCommon


@tagged('post_install', '-at_install')
class TestRegionAndReasons(DistMasterCommon):
    """M-01, L-CST-M-01, FR-REG-01, FR-REG-02; M-09, M-10, FR-RSN-01, FR-RSN-02, FLD-03, L-DATA-02."""

    def test_region_crud_and_unique_code(self):
        """FR-REG-01 / L-CST-M-01: ADM creates and edits; code unique per company; other roles read only."""
        region = self.env['dist.region'].with_user(self.adm).create({'name': 'South', 'code': 'S1'})
        region.with_user(self.adm).name = 'South-1'
        with mute_logger('odoo.sql_db'), self.assertRaises(IntegrityError), self.env.cr.savepoint():
            self.env['dist.region'].create({'name': 'Dup', 'code': 'N1'})
        self.env['dist.region'].create({'name': 'Same code other company', 'code': 'N1', 'company_id': self.c2.id})
        for user in (self.sup, self.whk, self.acc, self.aud):
            with self.assertRaises(AccessError, msg=user.login):
                self.env['dist.region'].with_user(user).create({'name': 'X', 'code': 'X%s' % user.id})

    def test_region_archive_guard(self):
        """FR-REG-02: archive refused while an active distributor or retailer is assigned, naming it;
        archived regions are hidden from selection lists."""
        with self.assertRaises(UserError) as cm:
            self.r1.with_user(self.adm).action_archive()
        self.assertIn('Dist One', str(cm.exception))
        empty = self.env['dist.region'].with_user(self.adm).create({'name': 'Empty', 'code': 'E1'})
        empty.with_user(self.adm).action_archive()
        self.assertFalse(empty.active)
        self.assertNotIn(empty.id, [r[0] for r in self.env['dist.region'].name_search('Empty')])

    def test_region_retailer_count(self):
        """M-01 retailer_count: active approved retailers only."""
        self.assertEqual(self.r1.retailer_count, 1)
        self.assertEqual(self.r2.retailer_count, 1)  # rt_r2 approved, rt_ta to approve

    def test_reasons_unique_per_company_and_global(self):
        """FR-RSN-01 / ISSUE-32: code unique per model and company, global records included."""
        Cash = self.env['dist.cash.reason'].with_user(self.adm)
        Cash.create({'name': 'Short', 'code': 'SHORT'})
        with mute_logger('odoo.sql_db'), self.assertRaises(IntegrityError), self.env.cr.savepoint():
            Cash.create({'name': 'Short again', 'code': 'SHORT'})
        Cash.create({'name': 'Short global', 'code': 'SHORT', 'company_id': False})
        with mute_logger('odoo.sql_db'), self.assertRaises(IntegrityError), self.env.cr.savepoint():
            Cash.create({'name': 'Global dup', 'code': 'RETAILER_CREDIT', 'company_id': False})
        self.env['dist.cancel.reason'].with_user(self.adm).create({'name': 'Wrong price', 'code': 'SHORT'})

    def test_system_reason_protected(self):
        """FR-RSN-02 / FLD-03 / L-DATA-02: data record exists; delete, archive, rename (any language)
        and setting is_system are refused, also for ADM."""
        reason = self.env.ref('dist_van_sales.reason_retailer_credit')
        self.assertEqual((reason.code, reason.is_system, reason.company_id.id), ('RETAILER_CREDIT', True, False))
        adm_reason = reason.with_user(self.adm)
        with self.assertRaises(UserError):
            adm_reason.unlink()
        with self.assertRaises(UserError):
            adm_reason.action_archive()
        with self.assertRaises(UserError):
            adm_reason.write({'name': 'Credit'})
        with self.assertRaises(UserError):
            adm_reason.update_field_translations('name', {'ar_001': 'ائتمان'})
        with self.assertRaises(UserError):
            self.env['dist.cash.reason'].with_user(self.adm).create({'name': 'Fake', 'code': 'FAKE', 'is_system': True})
        other = self.env['dist.cash.reason'].with_user(self.adm).create({'name': 'Other', 'code': 'OTH'})
        with self.assertRaises(UserError):
            other.with_user(self.adm).write({'is_system': True})
