from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from .common import DistCommon


@tagged('post_install', '-at_install')
class TestWarehouseCoherence(DistCommon):
    """RV-S1-02 (supervisor review 09): SET-W-02 … SET-W-04 must stay coherent — operation type
    default source = Delivery location and default destination = Customers; the route's pull rule
    uses that location, Customers and that operation type (M-11, SDD-07). An inconsistent
    configuration is never reported as initialized (operational)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.customers = env.ref('stock.stock_location_customers')
        cls.inv_admin = new_test_user(env, login='dist_inv_admin', groups='stock.group_stock_manager')
        Location = env['stock.location']
        cls.alt1 = Location.create({'name': 'Alt delivery 1', 'usage': 'internal', 'location_id': cls.wh1.view_location_id.id})
        cls.alt2 = Location.create({'name': 'Alt delivery 2', 'usage': 'internal', 'location_id': cls.wh2.view_location_id.id})

    def _type(self, wh, src, dest, name='Custom DD'):
        return self.env['stock.picking.type'].create({
            'name': name, 'code': 'outgoing', 'sequence_code': 'CDD', 'warehouse_id': wh.id,
            'default_location_src_id': src.id, 'default_location_dest_id': dest.id, 'company_id': wh.company_id.id})

    def _init(self, cfg):
        cfg.with_user(self.adm).action_initialize()
        self.assertTrue(cfg.is_initialized)
        return cfg

    def test_change_delivery_location_after_initialize_rejected(self):
        """Reproduction of RV-S1-02: moving the Delivery location away from the type/route is refused."""
        cfg = self._init(self.cfg1)
        before = cfg.delivery_location_id
        with self.assertRaises(ValidationError):
            cfg.with_user(self.adm).write({'delivery_location_id': self.wh1.lot_stock_id.id})
        self.env.invalidate_all()
        self.assertEqual(cfg.delivery_location_id, before)
        self.assertTrue(cfg.is_initialized)

    def test_change_operation_type_after_initialize_rejected(self):
        """A different (even coherent-looking) type than the route's rule uses is refused."""
        cfg = self._init(self.cfg1)
        other = self._type(self.wh1, cfg.delivery_location_id, self.customers, 'Second DD')
        with self.assertRaises(ValidationError):
            cfg.with_user(self.adm).write({'delivery_picking_type_id': other.id})

    def test_clearing_fields_rejected(self):
        """Clearing SET-W-01 … SET-W-03 of an initialized configuration is refused."""
        cfg = self._init(self.cfg1)
        for name in ('vehicles_view_location_id', 'delivery_location_id', 'delivery_picking_type_id'):
            with self.assertRaises(ValidationError, msg=name):
                cfg.with_user(self.adm).write({name: False})
        self.env.invalidate_all()
        self.assertTrue(cfg.is_initialized)

    def test_preselected_type_wrong_source_or_destination(self):
        """A preselected operation type must start at the Delivery location and end at Customers;
        it cannot be selected before the Delivery location."""
        wrong_src = self._type(self.wh2, self.wh2.lot_stock_id, self.customers, 'Wrong src')
        wrong_dest = self._type(self.wh2, self.alt2, self.wh2.lot_stock_id, 'Wrong dest')
        with self.assertRaises(ValidationError):
            self.cfg2.with_user(self.adm).write({'delivery_picking_type_id': wrong_src.id})
        with self.assertRaises(ValidationError):
            self.cfg2.with_user(self.adm).write({'delivery_location_id': self.alt2.id, 'delivery_picking_type_id': wrong_src.id})
        with self.assertRaises(ValidationError):
            self.cfg2.with_user(self.adm).write({'delivery_location_id': self.alt2.id, 'delivery_picking_type_id': wrong_dest.id})

    def test_partial_preselection_initializes_coherently(self):
        """Delivery location + coherent custom type preselected: Initialize builds the rest on them."""
        good = self._type(self.wh2, self.alt2, self.customers, 'Good DD')
        self.cfg2.with_user(self.adm).write({'delivery_location_id': self.alt2.id, 'delivery_picking_type_id': good.id})
        self.assertFalse(self.cfg2.is_initialized)
        self._init(self.cfg2)
        rule = self.cfg2.delivery_route_id.rule_ids
        self.assertEqual((rule.location_src_id, rule.picking_type_id, rule.location_dest_id), (self.alt2, good, self.customers))

    def test_external_change_makes_configuration_not_operational(self):
        """If an Inventory Administrator changes the type or the rule elsewhere, the configuration
        is no longer reported as initialized; Initialize refuses to "repair" existing records."""
        cfg = self._init(self.cfg1)
        cfg.delivery_picking_type_id.with_user(self.inv_admin).default_location_src_id = self.wh1.lot_stock_id
        cfg.invalidate_recordset()
        self.assertFalse(cfg.is_initialized)
        with self.assertRaises(UserError) as cm:
            cfg._dist_check_initialized()
        self.assertIn('source', str(cm.exception))
        before = self.counts()
        with self.assertRaises(UserError):
            cfg.with_user(self.adm).action_initialize()
        self.assertEqual(self.counts(), before)

    def test_rule_tampering_detected(self):
        """A route rule pointing elsewhere makes the configuration not operational."""
        cfg = self._init(self.cfg1)
        cfg.delivery_route_id.rule_ids.with_user(self.inv_admin).location_src_id = self.wh1.lot_stock_id
        cfg.invalidate_recordset()
        self.assertFalse(cfg.is_initialized)
        extra = self.env['stock.rule'].with_user(self.inv_admin).create({
            'name': 'extra', 'route_id': cfg.delivery_route_id.id, 'action': 'pull',
            'location_src_id': cfg.delivery_location_id.id, 'location_dest_id': self.customers.id,
            'picking_type_id': cfg.delivery_picking_type_id.id})
        cfg.delivery_route_id.rule_ids.filtered(lambda r: r != extra).sudo().location_src_id = cfg.delivery_location_id
        cfg.invalidate_recordset()
        self.assertFalse(cfg.is_initialized, 'route must have exactly one rule')

    def test_legitimate_reconfiguration(self):
        """Within current authority: an Inventory Administrator re-points the type and the rule,
        then ADM updates the configuration; the result is coherent and operational."""
        cfg = self._init(self.cfg1)
        cfg.delivery_picking_type_id.with_user(self.inv_admin).default_location_src_id = self.alt1
        cfg.delivery_route_id.rule_ids.with_user(self.inv_admin).location_src_id = self.alt1
        cfg.with_user(self.adm).write({'delivery_location_id': self.alt1.id})
        self.assertTrue(cfg.is_initialized)

    def test_partial_configuration_not_operational(self):
        """Partial configurations are never operational."""
        self.cfg2.with_user(self.adm).write({'delivery_location_id': self.alt2.id})
        self.assertFalse(self.cfg2.is_initialized)
        with self.assertRaises(UserError):
            self.cfg2._dist_check_initialized()
