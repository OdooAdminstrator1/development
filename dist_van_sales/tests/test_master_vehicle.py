import base64

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged
from odoo.tools import mute_logger

from .common import DistMasterCommon


@tagged('post_install', '-at_install')
class TestVehicle(DistMasterCommon):
    """M-04, L-CST-M-04, FR-VEH-01/02, BR-24, FLD-05, SE-03 (create), X-05, FR-SET-04 (Q-05),
    DEC-102 consumer, SET-W-05, Q-06, Q-07, Q-15; unavailable FR-VEH-03/04/05 paths."""

    def _locations(self):
        return self.env['stock.location'].with_context(active_test=False).search_count([])

    def _create(self, wh, plate='NEW-1', user=None, **vals):
        base = {'name': 'Van %s' % plate, 'plate_number': plate, 'home_warehouse_id': wh.id, 'default_template_id': self.tpl1.id}
        base.update(vals)
        return self.env['dist.vehicle'].with_user(user or self.adm).create(base)

    def test_create_builds_own_location(self):
        """FR-VEH-01 / SE-03: exactly one internal location named after the plate under the
        configuration's Vehicles location; X-05 link; ADM has no Inventory Administrator."""
        self.assertFalse(self.adm.has_group('stock.group_stock_manager'))
        before = self._locations()
        v = self._create(self.wh1, 'DEF-456')
        self.assertEqual(self._locations() - before, 1)
        loc = v.location_id
        self.assertEqual((loc.name, loc.usage, loc.location_id, loc.company_id),
                         ('DEF-456', 'internal', self.cfg1.vehicles_view_location_id, self.c1))
        self.assertEqual(loc.dist_vehicle_id, v)

    def test_van_location_display(self):
        """Q-15 / F-S1-01: module display warehouse-qualified; standard name unchanged."""
        self.assertEqual(self.v1.van_location_display, 'DW1/Vehicles/ABC-123')
        self.assertEqual(self.v1.location_id.complete_name, 'Vehicles/ABC-123')

    def test_create_refused_without_usable_configuration(self):
        """DEC-102 / SET-W-05 / Q-07: uninitialized, inconsistent, archived or missing configuration
        → error naming it; nothing created (no orphan location)."""
        cases = [(self.wh4, 'not initialized'), (self.wh5, 'archived'), (self.wh6, 'no distribution configuration')]
        for wh, text in cases:
            before = (self._locations(), self.env['dist.vehicle'].with_context(active_test=False).search_count([]))
            with self.assertRaises(UserError, msg=wh.name) as cm:
                self._create(wh, 'P-%s' % wh.code)
            self.assertIn(wh.display_name, str(cm.exception))
            self.assertIn(text, str(cm.exception))
            self.assertEqual((self._locations(), self.env['dist.vehicle'].with_context(active_test=False).search_count([])), before)
        self.cfg2.delivery_picking_type_id.sudo().default_location_src_id = self.wh2.lot_stock_id
        with self.assertRaises(UserError):
            self._create(self.wh2, 'INC-1')

    def test_create_requires_pricelist(self):
        """FR-SET-04 / Q-05."""
        self.c1.dist_pricelist_id = False
        with self.assertRaises(UserError) as cm:
            self._create(self.wh1, 'PL-1')
        self.assertIn('Distribution pricelist', str(cm.exception))

    def test_location_and_distributor_not_supplied(self):
        """Protected after defaults too: location_id / distributor_id from vals or context defaults refused."""
        with self.assertRaises(UserError):
            self._create(self.wh1, 'L-1', location_id=self.wh1.lot_stock_id.id)
        with self.assertRaises(UserError):
            self.env['dist.vehicle'].with_user(self.adm).with_context(default_distributor_id=self.d3.id).create({
                'name': 'X', 'plate_number': 'L-2', 'home_warehouse_id': self.wh1.id, 'default_template_id': self.tpl1.id})
        for vals in ({'location_id': self.wh1.lot_stock_id.id}, {'distributor_id': self.d3.id}):
            with self.assertRaises(UserError):
                self.v1.with_user(self.adm).write(vals)

    def test_failed_create_leaves_no_location(self):
        """Atomic SE-03: a failing vehicle (duplicate plate) leaves no new location."""
        before = self._locations()
        with mute_logger('odoo.sql_db'), self.assertRaises(Exception):
            with self.env.cr.savepoint():
                self._create(self.wh2, 'ABC-123')  # plate of v1 in the same company
                self.env.flush_all()
        self.assertEqual(self._locations(), before)

    def test_other_roles_cannot_create(self):
        for user in (self.sup, self.whk, self.acc, self.aud, self.csh):
            with self.assertRaises(AccessError, msg=user.login):
                self._create(self.wh1, 'R-%s' % user.id, user=user)

    def test_templates_rules(self):
        """FR-VEH-02 / BR-24: default required, not also an alternative."""
        with self.assertRaises(ValidationError):
            self.v1.with_user(self.adm).alt_template_ids = [(6, 0, [self.tpl1.id])]
        self.v1.with_user(self.adm).alt_template_ids = [(6, 0, [self.tpl2.id])]
        self.assertIn(self.v1, self.tpl2.vehicle_ids)  # FR-TPL-04

    def test_keeper_field_rule(self):
        """FLD-05 / RR-04b: WHK of WH1 changes templates and notes of V1 only."""
        self.v1.with_user(self.whk).write({'notes': 'ok', 'alt_template_ids': [(6, 0, [self.tpl2.id])]})
        with self.assertRaises(AccessError):
            self.v1.with_user(self.whk).write({'name': 'Renamed'})
        with self.assertRaises(AccessError):
            self.v2.with_user(self.whk).write({'notes': 'other warehouse'})

    def test_unavailable_lifecycle_paths(self):
        """Q-06: plate change stays refused; archiving an assigned vehicle stays unavailable
        (Q-VF-03). Archive and home-warehouse change themselves are tested in test_vehicle_followup."""
        adm_v = self.v1.with_user(self.adm)
        with self.assertRaises(UserError):
            adm_v.plate_number = 'NEW-PLATE'
        with self.assertRaises(UserError) as cm:
            adm_v.action_archive()
        self.assertIn('is assigned to Dist One; unassign it', str(cm.exception))   # Q-VF-03 (DEC-107)
        with self.assertRaises(UserError):
            self.v1.unlink()

    def test_van_stock_per_product(self):
        """Zero-stock basis: positive and negative quants of a product offset, per-product UoM
        rounding; the display total is separate."""
        Quant = self.env['stock.quant'].sudo()
        loc = self.v1.location_id
        Quant._update_available_quantity(self.prod_a, loc, 5)
        self.v1.invalidate_recordset()
        self.assertTrue(self.v1.van_has_stock)
        self.assertEqual(self.v1.van_qty_total, 5)
        Quant._update_available_quantity(self.prod_a, loc, -5)
        Quant._update_available_quantity(self.prod_b, loc, 0.0000001)
        self.v1.invalidate_recordset()
        self.assertFalse(self.v1.van_has_stock)

    def test_configuration_guards_with_vehicles(self):
        """Q-07 / X-05: Vehicles parent cannot change while vehicles use it; configuration with
        vehicles cannot be deleted (archive allowed, then no new vehicle); an actual vehicle
        location is never accepted as Delivery location."""
        other_view = self.env['stock.location'].create({'name': 'Vans 2', 'usage': 'view', 'location_id': self.wh1.view_location_id.id})
        with self.assertRaises(UserError):
            self.cfg1.with_user(self.adm).vehicles_view_location_id = other_view
        with self.assertRaises(UserError):
            self.cfg1.with_user(self.adm).unlink()
        with self.assertRaises(ValidationError) as cm:
            self.cfg1.with_user(self.adm).delivery_location_id = self.v1.location_id
        self.assertIn('must not be a vehicle location', str(cm.exception))
        self.cfg1.with_user(self.adm).active = False
        with self.assertRaises(UserError):
            self._create(self.wh1, 'ARCH-1')

    def test_import(self):
        """NFR-MIG-01: standard import creates a vehicle with its location (same checks)."""
        res = self.env['dist.vehicle'].with_user(self.adm).load(
            ['name', 'plate_number', 'home_warehouse_id/.id', 'default_template_id/.id'],
            [['Imported', 'IMP-1', str(self.wh1.id), str(self.tpl1.id)]])
        self.assertFalse(res['messages'], res['messages'])
        v = self.env['dist.vehicle'].browse(res['ids'])
        self.assertEqual(v.location_id.name, 'IMP-1')
        res = self.env['dist.vehicle'].with_user(self.adm).load(
            ['name', 'plate_number', 'home_warehouse_id/.id', 'default_template_id/.id'],
            [['Imported 2', 'IMP-2', str(self.wh4.id), str(self.tpl1.id)]])
        self.assertTrue(res['messages'])
        self.assertFalse(self.env['dist.vehicle'].search([('plate_number', '=', 'IMP-2')]))
