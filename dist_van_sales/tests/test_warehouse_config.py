from psycopg2 import IntegrityError

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged
from odoo.tools import mute_logger

from .common import DistCommon


@tagged('post_install', '-at_install')
class TestWarehouseConfig(DistCommon):
    """M-11, SET-W-00 … SET-W-05, FR-SET-02, FR-SET-03, SE-02 (DEC-101 D2), FR-SEC-02 pattern."""

    def test_unique_per_warehouse(self):
        """FR-SET-02 AC: a second configuration of the same warehouse fails (uniqueness)."""
        with mute_logger('odoo.sql_db'), self.assertRaises(IntegrityError):
            with self.env.cr.savepoint():
                self.env['dist.warehouse.config'].create({'warehouse_id': self.wh1.id})

    def test_initialize_creates_exactly_the_items(self):
        """FR-SET-03 AC / SET-W-01 … 04: first press creates 2 locations, 1 operation type,
        1 route, 1 rule with the specified attributes; ADM has no Inventory Administrator rights."""
        self.assertFalse(self.adm.has_group('stock.group_stock_manager'))
        before = self.counts()
        self.cfg1.with_user(self.adm).action_initialize()
        after = self.counts()
        self.assertEqual({k: after[k] - before[k] for k in after},
                         {'locations': 2, 'picking_types': 1, 'routes': 1, 'rules': 1})
        cfg = self.cfg1
        customers = self.env.ref('stock.stock_location_customers')
        veh = cfg.vehicles_view_location_id
        # SET-W-01 "<WH>/Vehicles": child of the warehouse view location. Odoo 17 displays view
        # locations without their parent path (stock.location._compute_complete_name), so the
        # displayed name is "Vehicles" (finding F-S1-01, relevant to FR-VEH-01 in Step 2).
        self.assertEqual((veh.name, veh.usage, veh.location_id, veh.company_id),
                         ('Vehicles', 'view', self.wh1.view_location_id, self.c1))
        self.assertTrue(veh.parent_path.startswith(self.wh1.view_location_id.parent_path))
        dlv = cfg.delivery_location_id
        self.assertEqual((dlv.complete_name, dlv.usage, dlv.location_id, dlv.company_id),
                         ('DW1/Distribution Delivery', 'internal', self.wh1.view_location_id, self.c1))
        pt = cfg.delivery_picking_type_id
        self.assertEqual((pt.name, pt.code, pt.sequence_code, pt.warehouse_id, pt.default_location_src_id,
                          pt.default_location_dest_id, pt.company_id),
                         ('Distribution Delivery', 'outgoing', 'DD', self.wh1, dlv, customers, self.c1))
        self.assertEqual(pt.display_name, 'Dist WH1: Distribution Delivery')
        self.assertNotEqual(pt, self.wh1.out_type_id)
        route = cfg.delivery_route_id
        self.assertEqual((route.name, route.sale_selectable, route.warehouse_selectable, route.product_selectable,
                          route.company_id), ('Distribution Delivery: DW1', True, False, False, self.c1))
        self.assertEqual(len(route.rule_ids), 1)
        rule = route.rule_ids
        self.assertEqual((rule.action, rule.location_src_id, rule.location_dest_id, rule.picking_type_id,
                          rule.procure_method, rule.company_id),
                         ('pull', dlv, customers, pt, 'make_to_stock', self.c1))
        self.assertTrue(cfg.is_initialized)

    def test_initialize_idempotent(self):
        """FR-SET-03 AC: pressing again creates nothing and keeps the values."""
        self.cfg1.with_user(self.adm).action_initialize()
        values = self.cfg1.read(['vehicles_view_location_id', 'delivery_location_id',
                                 'delivery_picking_type_id', 'delivery_route_id'])
        before = self.counts()
        action = self.cfg1.with_user(self.adm).action_initialize()
        self.assertEqual(self.counts(), before)
        self.assertIn('Nothing to create', action['params']['message'])
        self.assertEqual(self.cfg1.read(list(values[0])), values)

    def test_initialize_fills_only_missing(self):
        """FR-SET-03: existing values are never replaced and the existing record is not modified."""
        stock = self.wh2.lot_stock_id
        stock_vals = stock.read(['name', 'location_id', 'usage', 'active', 'write_date'])
        self.cfg2.with_user(self.adm).write({'delivery_location_id': stock.id})
        before = self.counts()
        self.cfg2.with_user(self.adm).action_initialize()
        after = self.counts()
        self.assertEqual(after['locations'] - before['locations'], 1)
        self.assertEqual(self.cfg2.delivery_location_id, stock)
        self.assertEqual(self.cfg2.delivery_picking_type_id.default_location_src_id, stock)
        self.assertEqual(stock.read(['name', 'location_id', 'usage', 'active', 'write_date']), stock_vals)

    def test_initialize_rights(self):
        """FR-SEC-02 pattern / SE-02: every non-ADM role gets AccessError, also by RPC-style call."""
        before = self.counts()
        for user in (self.sup, self.whk, self.csh, self.acc, self.aud, self.sup_aud, self.erp_mgr, self.sales, self.sysadmin):
            with self.assertRaises(AccessError, msg=user.login):
                self.cfg1.with_user(user).action_initialize()
        self.assertEqual(self.counts(), before)

    def test_initialize_foreign_company_refused(self):
        """SE-02 checks: a configuration of a company the caller has not selected is refused."""
        before = self.counts()
        with self.assertRaises(AccessError):
            self.cfg3.with_user(self.adm).action_initialize()
        with self.assertRaises(AccessError):
            self.cfg3.with_user(self.adm_c1c2).with_context(allowed_company_ids=[self.c1.id]).action_initialize()
        self.assertEqual(self.counts(), before)
        self.cfg3.with_user(self.adm_c1c2).with_context(allowed_company_ids=[self.c2.id, self.c1.id]).action_initialize()
        self.assertEqual(self.cfg3.delivery_route_id.company_id, self.c2)
        self.assertEqual(self.cfg3.vehicles_view_location_id.location_id, self.wh3.view_location_id)
        self.assertEqual(self.cfg3.delivery_location_id.complete_name, 'DW3/Distribution Delivery')

    def test_initialize_archived_refused(self):
        """FR-SET-03 step 1: an archived configuration cannot be initialized (SET-W-05)."""
        self.cfg1.active = False
        with self.assertRaises(UserError):
            self.cfg1.with_user(self.adm).action_initialize()

    def test_elevated_body_not_callable_without_checks(self):
        """SE-02: the elevated body refuses a non-superuser environment; private methods are not
        reachable over RPC (leading underscore)."""
        with self.assertRaises(AccessError):
            self.cfg1.with_user(self.adm)._dist_initialize_missing()

    def test_route_written_by_initialize_only(self):
        """SET-W-04: the route is read-only outside Initialize, also for crafted writes."""
        route = self.env['stock.route'].create({'name': 'Some route'})
        with self.assertRaises(UserError):
            self.cfg1.with_user(self.adm).write({'delivery_route_id': route.id})
        with self.assertRaises(UserError):
            self.cfg1.with_user(self.adm).with_context(dist_initialize=True).write({'delivery_route_id': route.id})
        with self.assertRaises(UserError):
            self.env['dist.warehouse.config'].with_user(self.adm).create(
                {'warehouse_id': self.env['stock.warehouse'].create({'name': 'X', 'code': 'DWX'}).id,
                 'delivery_route_id': route.id})

    def test_validations(self):
        """SET-W-01 … SET-W-03 validation constraints."""
        adm_cfg = self.cfg1.with_user(self.adm)
        wh1, wh2 = self.wh1, self.wh2
        with self.assertRaises(ValidationError):  # vehicles location must be a view location
            adm_cfg.write({'vehicles_view_location_id': wh1.lot_stock_id.id})
        with self.assertRaises(ValidationError):  # inside the warehouse
            adm_cfg.write({'vehicles_view_location_id': wh2.view_location_id.id})
        with self.assertRaises(ValidationError):  # not the warehouse view location itself
            adm_cfg.write({'vehicles_view_location_id': wh1.view_location_id.id})
        with self.assertRaises(ValidationError):  # delivery location must be internal
            adm_cfg.write({'delivery_location_id': wh1.view_location_id.id})
        with self.assertRaises(ValidationError):  # delivery location inside the warehouse
            adm_cfg.write({'delivery_location_id': wh2.lot_stock_id.id})
        with self.assertRaises(ValidationError):  # outgoing type
            adm_cfg.write({'delivery_picking_type_id': wh1.in_type_id.id})
        with self.assertRaises(ValidationError):  # not the standard delivery type
            adm_cfg.write({'delivery_picking_type_id': wh1.out_type_id.id})
        with self.assertRaises(ValidationError):  # type of the same warehouse
            adm_cfg.write({'delivery_picking_type_id': self.wh2.out_type_id.id})
        self.cfg1.with_user(self.adm).action_initialize()
        under_vehicles = self.env['stock.location'].create({
            'name': 'Van', 'usage': 'internal', 'location_id': self.cfg1.vehicles_view_location_id.id})
        with self.assertRaises(ValidationError):  # not a vehicle location
            adm_cfg.write({'delivery_location_id': under_vehicles.id})

    def test_warehouse_fixed_after_initialize(self):
        """SET-W-00: an initialized configuration keeps its warehouse."""
        self.cfg1.with_user(self.adm).action_initialize()
        new_wh = self.env['stock.warehouse'].create({'name': 'Dist WH9', 'code': 'DW9'})
        with self.assertRaises(UserError):
            self.cfg1.with_user(self.adm).write({'warehouse_id': new_wh.id})

    def test_initialized_check_helper(self):
        """SET-W-01 … 04 required for operation: helper used by later steps."""
        with self.assertRaises(UserError):
            self.cfg2._dist_check_initialized()
        self.cfg2.with_user(self.adm).action_initialize()
        self.assertTrue(self.cfg2._dist_check_initialized())
