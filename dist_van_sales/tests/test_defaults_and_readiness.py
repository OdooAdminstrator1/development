from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from .common import DistCommon


@tagged('post_install', '-at_install')
class TestCompanyCreateDefaults(DistCommon):
    """Review 11 finding 1 (FR-SET-01, SE-01): authorization applies to the *effective* values of
    SET-G-01 … SET-G-07 on company creation, including context defaults and user defaults
    (ir.default) that Odoo fills in through default_get — not only keys present in vals."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_admin = new_test_user(cls.env, login='dist_cc_admin', groups=','.join([
            'base.group_erp_manager', 'sales_team.group_sale_manager', 'stock.group_stock_manager',
            'account.group_account_manager']))

    def test_context_default_refused(self):
        """A context default for a distribution setting does not bypass the guard."""
        Company = self.env['res.company'].with_user(self.company_admin)
        with self.assertRaises(AccessError):
            Company.with_context(default_dist_max_open_days=9).create({'name': 'Ctx default co'})
        with self.assertRaises(AccessError):
            Company.with_context(default_dist_retailer_creation_mode='office_and_app').create({'name': 'Ctx default co 2'})

    def test_user_default_refused(self):
        """A stored user default (ir.default) for a distribution setting does not bypass the guard."""
        self.env['ir.default'].set('res.company', 'dist_unsynced_warning_hours', 48, user_id=self.company_admin.id)
        with self.assertRaises(AccessError):
            self.env['res.company'].with_user(self.company_admin).create({'name': 'User default co'})

    def test_canonical_and_unrelated_defaults_kept(self):
        """Ordinary creation keeps canonical distribution defaults; unrelated defaults still apply."""
        company = self.env['res.company'].with_user(self.company_admin).with_context(
            default_report_footer='Footer from context').create({'name': 'Plain default co'})
        self.assertEqual((company.dist_retailer_creation_mode, company.dist_unsynced_warning_hours,
                          company.dist_max_open_days), ('office_only', 12, 3))
        self.assertIn('Footer from context', company.report_footer)  # html field
        # a context default equal to the canonical value is harmless
        self.env['res.company'].with_user(self.company_admin).with_context(
            default_dist_max_open_days=3).create({'name': 'Canonical ctx co'})

    def test_authorized_callers_may_use_defaults(self):
        """Settings administrators (and the superuser) may create companies with non-canonical
        distribution defaults; validation still applies."""
        sysadmin = new_test_user(self.env, login='dist_cc_sys', groups='base.group_system,base.group_partner_manager')
        company = self.env['res.company'].with_user(sysadmin).with_context(
            default_dist_max_open_days=9).create({'name': 'Sysadmin default co'})
        self.assertEqual(company.dist_max_open_days, 9)


@tagged('post_install', '-at_install')
class TestRouteCreateDefault(DistCommon):
    """Review 11 finding 1, second part (SET-W-04): the Initialize-only route cannot be injected
    through a context default on configuration creation."""

    def test_route_context_default_refused(self):
        """A coherent existing route (left behind by a deleted configuration) cannot be attached
        to a new configuration through default_delivery_route_id; only Initialize sets it."""
        self.cfg1.with_user(self.adm).action_initialize()
        loc, pt, route = self.cfg1.delivery_location_id, self.cfg1.delivery_picking_type_id, self.cfg1.delivery_route_id
        vehicles = self.cfg1.vehicles_view_location_id
        self.cfg1.with_user(self.adm).unlink()
        with self.assertRaises(UserError) as cm:
            self.env['dist.warehouse.config'].with_user(self.adm).with_context(default_delivery_route_id=route.id).create({
                'warehouse_id': self.wh1.id, 'vehicles_view_location_id': vehicles.id,
                'delivery_location_id': loc.id, 'delivery_picking_type_id': pt.id})
        self.assertIn('Initialize', str(cm.exception))


@tagged('post_install', '-at_install')
class TestReadinessAfterStockEdits(DistCommon):
    """Review 11 finding 2 (M-11, SET-W-01 … SET-W-04, DEC-102): readiness reflects standard stock
    administration edits of the referenced records (usage, hierarchy, code, warehouse, active,
    company); the guard refuses use, and recovers when the record is corrected."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.inv_admin = new_test_user(cls.env, login='dist_rd_inv', groups='stock.group_stock_manager')

    def setUp(self):
        super().setUp()
        self.cfg1.with_user(self.adm).action_initialize()
        self.assertTrue(self.cfg1.is_initialized)

    def _assert_unusable_then_recover(self, record, vals_bad, vals_good):
        record.with_user(self.inv_admin).write(vals_bad)
        self.cfg1.invalidate_recordset()
        self.assertFalse(self.cfg1.is_initialized, vals_bad)
        with self.assertRaises(UserError) as cm:
            self.cfg1._dist_check_initialized()
        self.assertIn(self.wh1.display_name, str(cm.exception))
        with self.assertRaises(UserError):
            self.cfg1.with_user(self.adm).action_initialize()
        record.with_user(self.inv_admin).write(vals_good)
        self.cfg1.invalidate_recordset()
        self.assertTrue(self.cfg1.is_initialized, vals_good)
        self.assertTrue(self.cfg1._dist_check_initialized())

    def test_vehicles_location_usage_changed(self):
        self._assert_unusable_then_recover(self.cfg1.vehicles_view_location_id, {'usage': 'internal'}, {'usage': 'view'})

    def test_vehicles_location_moved_out_of_warehouse(self):
        loc = self.cfg1.vehicles_view_location_id
        self._assert_unusable_then_recover(loc, {'location_id': self.wh2.view_location_id.id},
                                           {'location_id': self.wh1.view_location_id.id})

    def test_delivery_location_moved_or_retyped(self):
        loc = self.cfg1.delivery_location_id
        self._assert_unusable_then_recover(loc, {'location_id': self.wh2.view_location_id.id},
                                           {'location_id': self.wh1.view_location_id.id})
        self._assert_unusable_then_recover(loc, {'usage': 'transit'}, {'usage': 'internal'})

    def test_delivery_location_archived(self):
        loc = self.cfg1.delivery_location_id
        self._assert_unusable_then_recover(loc, {'active': False}, {'active': True})

    def test_operation_type_code_or_warehouse_changed(self):
        pt = self.cfg1.delivery_picking_type_id
        # Odoo 17 recomputes a type's default locations when its code changes, so the correction
        # restores the code and the default source/destination (the readiness check catches both).
        customers = self.env.ref('stock.stock_location_customers')
        self._assert_unusable_then_recover(pt, {'code': 'internal'}, {
            'code': 'outgoing', 'default_location_src_id': self.cfg1.delivery_location_id.id,
            'default_location_dest_id': customers.id})
        self._assert_unusable_then_recover(pt, {'warehouse_id': self.wh2.id}, {'warehouse_id': self.wh1.id})

    def test_operation_type_archived(self):
        pt = self.cfg1.delivery_picking_type_id
        self._assert_unusable_then_recover(pt, {'active': False}, {'active': True})

    def test_route_or_rule_archived(self):
        route = self.cfg1.delivery_route_id
        self._assert_unusable_then_recover(route, {'active': False}, {'active': True})
        rule = route.rule_ids
        self._assert_unusable_then_recover(rule, {'active': False}, {'active': True})
