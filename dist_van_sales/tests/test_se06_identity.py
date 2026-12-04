from odoo import SUPERUSER_ID
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from .common import DistOpsCommon



@tagged('post_install', '-at_install')
class TestSe06ExecutionIdentity(DistOpsCommon):
    def setUp(self):
        super().setUp()
        from unittest.mock import patch
        from odoo.addons.dist_van_sales.models import van_count as se06
        gate = patch.object(se06, 'VAN_COUNT_APPLY_ENABLED', True)
        gate.start()
        self.addCleanup(gate.stop)

    """Probes P-S3-00 / P-S3-01 (Q-S3-01/02, FR-STK-01, SE-06): which execution identity can apply a
    van count through the standard Physical Inventory logic while keeping the real actor. Nothing
    here connects van counts to a user workflow; the A-17 boundary is exercised directly."""

    def _van_quant(self, user, counted=3):
        quant = self.env['stock.quant'].search([('location_id', '=', self.v1.location_id.id), ('product_id', '=', self.prod_a.id)])
        q = quant.with_user(user).with_context(inventory_mode=True)
        q.inventory_quantity = counted          # standard count entry (stock user right)
        return q

    def _inventory_moves(self):
        return self.env['stock.move'].search([('is_inventory', '=', True), '|', ('location_id', '=', self.v1.location_id.id),
                                              ('location_dest_id', '=', self.v1.location_id.id)])

    def test_p_s3_00_identities(self):
        """P-S3-00 revisited (assignment 17): outside the SE-06 frame every identity is refused on van
        stock — the keeper, the keeper with sudo(), and the superuser — by the single module rule."""
        q = self._van_quant(self.whk)
        for label, call in (('keeper', q.action_apply_inventory), ('keeper sudo', q.sudo().action_apply_inventory),
                            ('superuser', q.with_user(SUPERUSER_ID).action_apply_inventory)):
            with self.subTest(label), self.assertRaisesRegex(UserError, 'Apply van count'):
                call()
        self.assertFalse(self._inventory_moves())

    # ------------------------------------------------------------------ real boundary (A-17)
    def _line(self, quant, counted):
        return {'product_id': quant.product_id.id, 'location_id': quant.location_id.id, 'lot_id': quant.lot_id.id,
                'package_id': quant.package_id.id, 'owner_id': quant.owner_id.id,
                'expected_qty': quant.quantity, 'counted_qty': counted}

    def _quant(self, location, product, lot=None):
        return self.env['stock.quant'].search([('location_id', '=', location.id), ('product_id', '=', product.id),
                                               ('lot_id', '=', lot.id if lot else False), ('package_id', '=', False),
                                               ('owner_id', '=', False)])

    def test_boundary_warehouse_count_by_keeper(self):
        """Exact quant applied through standard action_apply_inventory; the keeper is the actor."""
        quant = self._quant(self.v1.location_id, self.prod_a)
        moves = self.v1.with_user(self.whk)._dist_apply_van_count([self._line(quant, 3)], 'warehouse_count')
        self.assertEqual((len(moves), moves.create_uid, moves.state, moves.is_inventory, quant.quantity),
                         (1, self.whk, 'done', True, 3))
        self.assertEqual(moves, self._inventory_moves())
        self.assertFalse(quant.inventory_quantity_set)

    def test_boundary_roles_and_scope(self):
        quant = self._quant(self.v1.location_id, self.prod_a)
        line = [self._line(quant, 3)]
        for user, op in ((self.sup, 'warehouse_count'), (self.csh, 'warehouse_count'), (self.whk, 'handover'),
                         (self.aud, 'warehouse_count')):
            with self.assertRaises(AccessError, msg='%s %s' % (user.login, op)):
                self.v1.with_user(user)._dist_apply_van_count(line, op)
        self.env['stock.quant']._update_available_quantity(self.prod_a, self.v2.location_id, 2)
        q2 = self._quant(self.v2.location_id, self.prod_a)
        with self.assertRaises(AccessError):                                 # WH2 van, WH1 keeper (RR-04b)
            self.v2.with_user(self.whk)._dist_apply_van_count([self._line(q2, 1)], 'warehouse_count')
        moves = self.v1.with_user(self.adm)._dist_apply_van_count(line, 'handover')   # ADM handover
        self.assertEqual(moves.create_uid, self.adm)

    def test_boundary_refuses_foreign_and_mixed_quants(self):
        """Multiple vans and mixed quants: a line of another van or of warehouse stock refuses the
        whole count; nothing is applied."""
        self.env['stock.quant']._update_available_quantity(self.prod_a, self.v2.location_id, 2)
        self.env['stock.quant']._update_available_quantity(self.prod_a, self.wh1.lot_stock_id, 7)
        own = self._quant(self.v1.location_id, self.prod_a)
        for foreign in (self._quant(self.v2.location_id, self.prod_a), self._quant(self.wh1.lot_stock_id, self.prod_a)):
            with self.assertRaises(UserError):
                self.v1.with_user(self.adm)._dist_apply_van_count([self._line(own, 3), self._line(foreign, 0)], 'handover')
        self.assertFalse(self._inventory_moves())
        self.assertEqual(own.quantity, 4)

    def test_boundary_stale_and_revised_input(self):
        quant = self._quant(self.v1.location_id, self.prod_a)
        line = self._line(quant, 3)
        self.env['stock.quant']._update_available_quantity(self.prod_a, self.v1.location_id, 1)  # stock moved since
        with self.assertRaisesRegex(UserError, 'changed'):
            self.v1.with_user(self.whk)._dist_apply_van_count([line], 'warehouse_count')
        with self.assertRaises(UserError):                                    # duplicate line
            self.v1.with_user(self.whk)._dist_apply_van_count([self._line(quant, 3)] * 2, 'warehouse_count')
        self.assertFalse(self._inventory_moves())

    def test_boundary_exact_lot_identity(self):
        tracked = self.env['product.product'].create({'name': 'Dist lot count', 'type': 'product', 'tracking': 'lot',
                                                      'dist_sold_by_distributors': True})
        l1, l2 = (self.env['stock.lot'].create({'name': n, 'product_id': tracked.id, 'company_id': self.c1.id}) for n in ('C1', 'C2'))
        Quant = self.env['stock.quant']
        Quant._update_available_quantity(tracked, self.v1.location_id, 5, lot_id=l1)
        Quant._update_available_quantity(tracked, self.v1.location_id, 3, lot_id=l2)
        q1, q2 = self._quant(self.v1.location_id, tracked, l1), self._quant(self.v1.location_id, tracked, l2)
        moves = self.v1.with_user(self.adm)._dist_apply_van_count([self._line(q1, 4)], 'handover')
        self.assertEqual((moves.move_line_ids.lot_id, q1.quantity, q2.quantity), (l1, 4, 3))
        package = self.env['stock.quant.package'].create({'name': 'PK1'})
        owner = self.env['res.partner'].create({'name': 'Owner'})
        Quant._update_available_quantity(self.prod_a, self.v1.location_id, 2, package_id=package)
        Quant._update_available_quantity(self.prod_a, self.v1.location_id, 6, owner_id=owner)
        Q = self.env['stock.quant']
        qp = Q.search([('location_id', '=', self.v1.location_id.id), ('package_id', '=', package.id)])
        qo = Q.search([('location_id', '=', self.v1.location_id.id), ('owner_id', '=', owner.id)])
        plain = self._quant(self.v1.location_id, self.prod_a).filtered(lambda q: not q.package_id and not q.owner_id)
        moves = self.v1.with_user(self.adm)._dist_apply_van_count([self._line(qp, 1), self._line(qo, 5)], 'handover')
        self.assertEqual((qp.quantity, qo.quantity, plain.quantity), (1, 5, 4))
        self.assertEqual(set(moves.move_line_ids.mapped(lambda l: (l.package_id, l.owner_id))),
                         {(package, self.env['res.partner']), (self.env['stock.quant.package'], owner)})

    def test_capability_is_exact_and_short_lived(self):
        """Outside the method the capability is dead; a superset, a different value or a forged
        context never satisfies the manager check; other group checks are untouched."""
        from odoo.addons.dist_van_sales.models.van_count import _VanCountCapability
        quant = self._quant(self.v1.location_id, self.prod_a)
        self.env['stock.quant']._update_available_quantity(self.prod_a, self.wh1.lot_stock_id, 7)
        other = self._quant(self.wh1.lot_stock_id, self.prod_a)
        q = quant.with_user(self.whk).with_context(inventory_mode=True)
        q.inventory_quantity = 3
        cap = _VanCountCapability(quant, self.v1, 'warehouse_count', {quant.id: 3})
        elevated = q.sudo().with_context(dist_se06=cap)
        self.assertFalse(elevated.user_has_groups('stock.group_stock_manager'), 'not live')
        cap.live = True
        self.assertTrue(elevated.user_has_groups('stock.group_stock_manager'))
        self.assertFalse((elevated | other.sudo()).user_has_groups('stock.group_stock_manager'), 'superset')
        self.assertFalse(elevated.user_has_groups('base.group_system'), 'other groups standard')
        self.assertFalse(q.with_context(dist_se06=cap).user_has_groups('stock.group_stock_manager'), 'not su')
        q.inventory_quantity = 2
        self.assertFalse(elevated.user_has_groups('stock.group_stock_manager'), 'different value')
        self.assertFalse(q.sudo().with_context(dist_se06='cap').user_has_groups('stock.group_stock_manager'), 'forged')
        cap.live = False

    def test_standard_paths_unchanged(self):
        """Standard Physical Inventory: the keeper's wizard and automatic apply on the van are still
        refused by the standard manager check; an Inventory Administrator counts warehouse stock as
        usual; a keeper's warehouse count is refused as standard."""
        quant = self._quant(self.v1.location_id, self.prod_a)
        q = quant.with_user(self.whk).with_context(inventory_mode=True)
        q.inventory_quantity = 3
        with self.assertRaises(AccessError):                                  # standard wizard: manager-only ACL
            self.env['stock.inventory.adjustment.name'].with_user(self.whk).create({'quant_ids': [(6, 0, quant.ids)]})
        with self.assertRaises(UserError):
            q.write({'inventory_quantity_auto_apply': 2})
        self.assertEqual(quant.quantity, 4)
        manager = new_test_user(self.env, login='dist_inv_mgr', groups='stock.group_stock_manager')
        self.env['stock.quant']._update_available_quantity(self.prod_c, self.wh1.lot_stock_id, 5)
        wq = self._quant(self.wh1.lot_stock_id, self.prod_c).with_user(manager).with_context(inventory_mode=True)
        wq.inventory_quantity = 4
        wq.action_apply_inventory()
        self.assertEqual(wq.quantity, 4)
        kq = wq.with_user(self.whk)
        kq.inventory_quantity = 3
        with self.assertRaisesRegex(UserError, 'stock manager'):
            kq.action_apply_inventory()

    def test_boundary_rollback(self):
        quant = self._quant(self.v1.location_id, self.prod_a)
        with self.assertRaises(RuntimeError), self.env.cr.savepoint():
            self.v1.with_user(self.whk)._dist_apply_van_count([self._line(quant, 1)], 'warehouse_count')
            raise RuntimeError('later failure in the same unit of work')
        self.env.invalidate_all()
        self.assertFalse(self._inventory_moves())
        self.assertEqual(quant.quantity, 4)

    def test_only_gated_workflows_call_the_boundary(self):
        """The boundary is called only by the two reviewed workflows, and both check the gate first."""
        import inspect
        from odoo.addons.dist_van_sales import models as module_models, wizards as module_wizards
        callers = []
        for module in (module_models.dist_vehicle, module_models.dist_distributor_day, module_models.stock_extensions,
                       module_models.dist_business_day, module_wizards.van_count, module_wizards.vehicle_reassign,
                       module_wizards.topup, module_wizards.stock_done):
            src = inspect.getsource(module)
            if '_dist_apply_van_count(' in src:
                callers.append(module.__name__.rsplit('.', 1)[1])
                self.assertIn('dist_check_van_count_enabled()', src)
        self.assertEqual(sorted(callers), ['van_count', 'vehicle_reassign'])
