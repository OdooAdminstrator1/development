from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from odoo.addons.dist_van_sales.models import van_count as se06
from .common import DistOpsCommon


@tagged('post_install', '-at_install')
class TestVanCountWorkflows(DistOpsCommon):
    """Assignment 16: FR-STK-01 warehouse count (Count van + Apply van count) and FR-VEH-08 W-02
    handover count wired to SE-06 (A-17). The gate is enabled only inside these tests."""

    def setUp(self):
        super().setUp()
        gate = patch.object(se06, 'VAN_COUNT_APPLY_ENABLED', True)
        gate.start()
        self.addCleanup(gate.stop)
        self.quant = self._q(self.v1, self.prod_a)

    def _q(self, vehicle, product, **ident):
        dom = [('location_id', '=', vehicle.location_id.id), ('product_id', '=', product.id)]
        dom += [(k, '=', v.id if v else False) for k, v in ident.items()]
        return self.env['stock.quant'].search(dom)

    def _count(self, quant, qty, user=None):
        q = quant.with_user(user or self.whk).with_context(inventory_mode=True)
        q.inventory_quantity = qty
        return q

    def _transfer(self, src, dest, qty=1, product=None):
        """A real standard transfer (validated): bumps the van revision like any stock change."""
        product = product or self.prod_a
        picking = self.env['stock.picking'].create({
            'picking_type_id': self.wh1.int_type_id.id, 'location_id': src.id, 'location_dest_id': dest.id,
            'move_ids': [(0, 0, {'name': 't', 'product_id': product.id, 'product_uom_qty': qty, 'product_uom': product.uom_id.id,
                                 'location_id': src.id, 'location_dest_id': dest.id})]})
        picking.action_confirm()
        picking.move_ids.quantity = qty
        picking.move_ids.picked = True
        picking.button_validate()
        return picking

    def _open_count(self, user=None, vehicle=None):
        action = (vehicle or self.v1).with_user(user or self.whk).action_apply_van_count()
        return self.env['dist.van.count.wizard'].browse(action['res_id']).with_user(user or self.whk)

    # ------------------------------------------------------------------ warehouse count
    def test_gate_closed_by_default(self):
        with patch.object(se06, 'VAN_COUNT_APPLY_ENABLED', False):
            self._count(self.quant, 3)
            with self.assertRaisesRegex(UserError, 'not enabled'):
                self.v1.with_user(self.whk).action_apply_van_count()
            self._empty_and_reassign_refused()

    def _empty_and_reassign_refused(self):
        with self.assertRaisesRegex(UserError, 'not enabled'):
            self.env['dist.vehicle.reassign.wizard'].with_user(self.adm).create(
                {'vehicle_id': self.v1.id, 'new_distributor_id': self.d3.id, 'mode': 'handover_count'}).action_confirm()

    def test_count_van_entry_and_roles(self):
        """Count van opens the standard Physical Inventory on the van; WHK/ADM only, in scope."""
        action = self.v1.with_user(self.whk).action_count_van()
        self.assertEqual((action['res_model'], action['domain'], action['context']['inventory_mode']),
                         ('stock.quant', [('location_id', 'child_of', self.v1.location_id.id)], True))
        for user in (self.sup, self.csh, self.aud):
            with self.assertRaises(AccessError, msg=user.login):
                self.v1.with_user(user).action_count_van()
            with self.assertRaises(AccessError, msg=user.login):
                self.v1.with_user(user).action_apply_van_count()
        with self.assertRaises(AccessError):                       # WH1 keeper, WH2 van
            self.v2.with_user(self.whk).action_count_van()

    def test_warehouse_count_exact_moves(self):
        """Keeper counts 3 (of 4) and finds a new product (2): exactly two inventory moves by the
        keeper; earlier and unrelated inventory moves are not captured."""
        manager = new_test_user(self.env, login='dist_cnt_mgr', groups='stock.group_stock_manager')
        self.env['stock.quant']._update_available_quantity(self.prod_c, self.wh1.lot_stock_id, 5)
        wq = self.env['stock.quant'].search([('location_id', '=', self.wh1.lot_stock_id.id), ('product_id', '=', self.prod_c.id)])
        wq = wq.with_user(manager).with_context(inventory_mode=True)
        wq.inventory_quantity = 4
        wq.action_apply_inventory()                                # pre-existing ordinary count
        before = self.env['stock.move'].search([('is_inventory', '=', True)])
        self._count(self.quant, 3)
        new = self.env['stock.quant'].with_user(self.whk).with_context(inventory_mode=True).create(
            {'product_id': self.prod_b.id, 'location_id': self.v1.location_id.id, 'inventory_quantity': 2})
        wizard = self._open_count()
        self.assertEqual({(l.product_id, l.quantity, l.counted_qty) for l in wizard.line_ids},
                         {(self.prod_a, 4.0, 3.0), (self.prod_b, 0.0, 2.0)})
        wizard.action_confirm()
        moves = wizard.move_ids
        self.assertEqual(moves, self.env['stock.move'].search([('is_inventory', '=', True)]) - before)
        self.assertEqual({(m.product_id, m.product_uom_qty, m.location_id == self.v1.location_id, m.create_uid, m.state)
                          for m in moves},
                         {(self.prod_a, 1.0, True, self.whk, 'done'), (self.prod_b, 2.0, False, self.whk, 'done')})
        self.assertEqual((self.quant.quantity, new.quantity, self.quant.inventory_quantity_set), (3.0, 2.0, False))
        self.assertIn('Van count applied', self.v1.message_ids[0].body)
        with self.assertRaisesRegex(UserError, 'already applied'):      # replay of the same confirmation
            wizard.action_confirm()
        with self.assertRaisesRegex(UserError, 'no counted quantities'):  # nothing left to apply
            self._open_count()
        self.assertEqual(len(self.env['stock.move'].search([('is_inventory', '=', True)]) - before), 2)

    def test_no_change_count(self):
        self._count(self.quant, 4)
        wizard = self._open_count()
        wizard.action_confirm()
        self.assertFalse(wizard.move_ids)
        self.assertEqual((self.quant.quantity, self.quant.inventory_quantity_set), (4.0, False))

    def test_stock_changed_and_returned_is_stale(self):
        """ABA: one unit leaves the van and comes back (real transfers) — the quantity is equal again
        but the count predates both moves: refused (van revision), nothing applied."""
        self._count(self.quant, 2)
        wizard = self._open_count()
        self._transfer(self.v1.location_id, self.wh1.lot_stock_id)
        self._transfer(self.wh1.lot_stock_id, self.v1.location_id)
        self.assertEqual(self.quant.quantity, 4.0)
        with self.assertRaisesRegex(UserError, 'changed since the count was opened'):
            wizard.action_confirm()
        self.assertEqual((self.quant.quantity, wizard.state), (4.0, 'draft'))

    def test_count_edited_after_opening(self):
        self._count(self.quant, 3)
        wizard = self._open_count()
        self._count(self.quant, 1)
        with self.assertRaisesRegex(UserError, 'counted quantities changed'):
            wizard.action_confirm()
        with self.assertRaises(UserError):                          # the confirmation cannot be edited
            wizard.write({'state': 'done'})

    def test_rollback_after_apply(self):
        self._count(self.quant, 1)
        wizard = self._open_count()
        before = self.env['stock.move'].search_count([('is_inventory', '=', True)])
        with patch.object(type(self.env['dist.vehicle']), 'message_post', side_effect=RuntimeError('audit failure')):
            with self.assertRaises(RuntimeError), self.env.cr.savepoint():
                wizard.action_confirm()
        self.env.invalidate_all()
        self.assertEqual(self.env['stock.move'].search_count([('is_inventory', '=', True)]), before)
        self.assertEqual((self.quant.quantity, self.quant.inventory_quantity, self.quant.inventory_quantity_set, wizard.state),
                         (4.0, 1.0, True, 'draft'))

    def test_tracked_without_lot_refused(self):
        tracked = self.env['product.product'].create({'name': 'Dist tracked cnt', 'type': 'product', 'tracking': 'lot',
                                                      'dist_sold_by_distributors': True})
        self.env['stock.quant'].with_user(self.whk).with_context(inventory_mode=True).create(
            {'product_id': tracked.id, 'location_id': self.v1.location_id.id, 'inventory_quantity': 2})
        wizard = self._open_count()
        with self.assertRaisesRegex(UserError, 'tracked'):
            wizard.action_confirm()

    def test_day_entry_points(self):
        day = self.env['dist.distributor.day'].with_user(self.sup).create({'business_day_id': self.bd.id,
                                                                             'distributor_id': self.d1.id})
        self.assertEqual(day.with_user(self.whk).action_count_van()['domain'],
                         [('location_id', 'child_of', self.v1.location_id.id)])
        self._count(self.quant, 3)
        action = day.with_user(self.whk).action_apply_van_count()
        wizard = self.env['dist.van.count.wizard'].browse(action['res_id']).with_user(self.whk)
        wizard.action_confirm()
        self.assertEqual(wizard.distributor_day_id, day)
        self.assertIn('Van count applied', day.message_ids[0].body)
        with self.assertRaises(AccessError):
            day.with_user(self.sup).action_count_van()

    # ------------------------------------------------------------------ W-02 handover count
    def _handover(self, new=None, counted=None, vehicle=None):
        vehicle = vehicle or self.v1
        Wizard = self.env['dist.vehicle.reassign.wizard'].with_user(self.adm).with_context(default_vehicle_id=vehicle.id)
        defaults = Wizard.default_get(['line_ids', 'vehicle_id'])
        lines = []
        for command in defaults['line_ids']:
            vals = dict(command[2])
            if counted and vals['quant_id'] in counted:
                vals['counted_qty'] = counted[vals['quant_id']]
            lines.append((0, 0, vals))
        return Wizard.create({'vehicle_id': vehicle.id, 'new_distributor_id': new.id if new else False,
                              'mode': 'handover_count', 'line_ids': lines})

    def test_handover_reassign_atomic(self):
        """A→B with a handover count 3 of 4: one inventory move by ADM; B's new row links exactly
        that move; A's row keeps its data; the van keeps 3 units for B."""
        old_row = self.env['dist.assignment.history'].search([('vehicle_id', '=', self.v1.id), ('date_to', '=', False)])
        before = self.env['stock.move'].search([('is_inventory', '=', True)])
        wizard = self._handover(self.d3, {self.quant.id: 3})
        wizard.action_confirm()
        moves = self.env['stock.move'].search([('is_inventory', '=', True)]) - before
        new_row = self.env['dist.assignment.history'].search([('vehicle_id', '=', self.v1.id), ('date_to', '=', False)])
        self.assertEqual((len(moves), moves.product_uom_qty, moves.create_uid), (1, 1.0, self.adm))
        self.assertEqual((new_row.distributor_id, new_row.handover_mode, new_row.handover_move_ids),
                         (self.d3, 'handover_count', moves))
        self.assertFalse(old_row.handover_move_ids)
        self.assertEqual((self.v1.distributor_id, self.quant.quantity), (self.d3, 3.0))
        self.assertTrue(any(moves[0].reference in (m.body or '') for m in self.v1.message_ids))

    def test_handover_unassign_lists_moves(self):
        """Q-VF-01: unassignment opens no row; the moves are in the vehicle audit trail."""
        self._handover(None, {self.quant.id: 2}).action_confirm()
        rows = self.env['dist.assignment.history'].search([('vehicle_id', '=', self.v1.id)])
        self.assertTrue(all(rows.mapped('date_to')))
        note = next(m.body for m in self.v1.message_ids if 'Handover inventory moves' in (m.body or ''))
        self.assertIn('Unassigned from', note)

    def test_handover_stale_and_forged(self):
        wizard = self._handover(self.d3, {self.quant.id: 3})
        self._transfer(self.v1.location_id, self.wh1.lot_stock_id)
        self._transfer(self.wh1.lot_stock_id, self.v1.location_id)          # ABA
        with self.assertRaisesRegex(UserError, 'changed since the count was opened'):
            wizard.action_confirm()
        self.assertEqual((self.v1.distributor_id, self.quant.quantity), (self.d1, 4.0))
        self.env['stock.quant']._update_available_quantity(self.prod_a, self.v2.location_id, 2)
        foreign = self._q(self.v2, self.prod_a)
        with self.assertRaisesRegex(UserError, 'does not belong'):
            self.env['dist.vehicle.reassign.wizard'].with_user(self.adm).create({
                'vehicle_id': self.v1.id, 'new_distributor_id': self.d3.id, 'mode': 'handover_count',
                'line_ids': [(0, 0, {'quant_id': foreign.id, 'counted_qty': 0})]})
        replay = self._handover(self.d3)
        replay.action_confirm()
        with self.assertRaisesRegex(UserError, 'already applied'):
            replay.action_confirm()

    def test_handover_rollback(self):
        wizard = self._handover(self.d3, {self.quant.id: 1})
        rows = self.env['dist.assignment.history'].search([('vehicle_id', '=', self.v1.id)]).read(['date_to'])
        before = self.env['stock.move'].search_count([('is_inventory', '=', True)])
        with patch.object(type(self.env['dist.vehicle']), 'message_post', side_effect=RuntimeError('audit failure')):
            with self.assertRaises(RuntimeError), self.env.cr.savepoint():
                wizard.action_confirm()
        self.env.invalidate_all()
        self.assertEqual(self.env['stock.move'].search_count([('is_inventory', '=', True)]), before)
        self.assertEqual(self.env['dist.assignment.history'].search([('vehicle_id', '=', self.v1.id)]).read(['date_to']), rows)
        self.assertEqual((self.v1.distributor_id, self.quant.quantity), (self.d1, 4.0))

    def test_zero_stock_and_stock_done_do_not_use_se06(self):
        calls = []
        original = type(self.env['dist.vehicle'])._dist_apply_van_count

        def spy(vehicle, *args, **kwargs):
            calls.append(args)
            return original(vehicle, *args, **kwargs)
        with patch.object(type(self.env['dist.vehicle']), '_dist_apply_van_count', spy):
            self.env['dist.vehicle.reassign.wizard'].with_user(self.adm).create(
                {'vehicle_id': self.v2.id, 'mode': 'zero_stock'}).action_confirm()
            day = self.env['dist.distributor.day'].with_user(self.sup).create({'business_day_id': self.bd.id,
                                                                                 'distributor_id': self.d1.id})
            day._dist_system().write({'state': 'pending'})  # FIXTURE-ONLY
            day.with_user(self.whk).action_stock_done()
        self.assertEqual(calls, [])


@tagged('post_install', '-at_install')
class TestVanCountGate(DistOpsCommon):
    """Assignment 17: one server rule for every van inventory apply, gate on and off; protected
    confirmation snapshots; Counted by / Applied by."""

    def setUp(self):
        super().setUp()
        self.quant = self.env['stock.quant'].search([('location_id', '=', self.v1.location_id.id), ('product_id', '=', self.prod_a.id)])
        self.inv_adm = new_test_user(self.env, login='dist_adm_invmgr', groups='dist_van_sales.group_dist_admin,stock.group_stock_manager')
        self.whk2 = new_test_user(self.env, login='dist_whk2', groups='dist_van_sales.group_dist_keeper')
        self.whk2.dist_allowed_warehouse_ids = [(6, 0, self.wh1.ids)]

    def _gate(self, on=True):
        p = patch.object(se06, 'VAN_COUNT_APPLY_ENABLED', on)
        p.start()
        self.addCleanup(p.stop)

    def _count(self, quant, qty, user):
        q = quant.with_user(user).with_context(inventory_mode=True)
        q.inventory_quantity = qty
        return q

    def _inv_moves(self):
        return self.env['stock.move'].search([('is_inventory', '=', True)])

    def test_standard_paths_refused_on_van_for_everyone(self):
        """Standard Apply, Apply All (adjustment wizard), conflict wizard, tracking confirmation,
        automatic apply, quant deletion and the superuser: all refused on van stock, gate on or off,
        also for a Distribution Admin who is an Inventory Administrator."""
        for gate in (False, True):
            with patch.object(se06, 'VAN_COUNT_APPLY_ENABLED', gate):
                before = self._inv_moves()
                q = self._count(self.quant, 3, self.inv_adm)
                calls = {
                    'Apply': lambda: q.action_apply_inventory(),
                    'Apply All wizard': lambda: self.env['stock.inventory.adjustment.name'].with_user(self.inv_adm).create(
                        {'quant_ids': [(6, 0, q.ids)]}).action_apply(),
                    'conflict wizard': lambda: self.env['stock.inventory.conflict'].with_user(self.inv_adm).create(
                        {'quant_ids': [(6, 0, q.ids)]}).action_keep_counted_quantity(),
                    'tracking confirmation': lambda: self.env['stock.track.confirmation'].with_user(self.inv_adm).create(
                        {'quant_ids': [(6, 0, q.ids)]}).action_confirm(),
                    'automatic apply': lambda: q.write({'inventory_quantity_auto_apply': 2}),
                    'superuser apply': lambda: self.quant.sudo()._apply_inventory(),
                }
                for label, call in calls.items():
                    with self.subTest(gate=gate, path=label), self.assertRaisesRegex(UserError, 'Apply van count'), \
                            self.env.cr.savepoint():
                        call()
                with self.subTest(gate=gate, path='quant deletion'), self.assertRaises(UserError), self.env.cr.savepoint():
                    q.unlink()   # refused by Odoo's quant ACL first; the module rule would refuse it next
                self.assertEqual(self._inv_moves(), before)
                self.assertEqual(self.quant.quantity, 4)

    def test_mixed_selection_refused_before_any_move(self):
        self.env['stock.quant']._update_available_quantity(self.prod_a, self.wh1.lot_stock_id, 5)
        wq = self.env['stock.quant'].search([('location_id', '=', self.wh1.lot_stock_id.id), ('product_id', '=', self.prod_a.id)])
        both = (self.quant | wq).with_user(self.inv_adm).with_context(inventory_mode=True)
        both.inventory_quantity = 1
        before = len(self._inv_moves())
        with self.assertRaisesRegex(UserError, 'mixes van stock'):
            both.action_apply_inventory()
        self.assertEqual((self.quant.quantity, wq.quantity, len(self._inv_moves()) - before), (4, 5, 0))
        wq.with_user(self.inv_adm).with_context(inventory_mode=True).action_apply_inventory()   # ordinary: standard
        self.assertEqual(wq.quantity, 1)

    def test_frame_refused_while_gate_off(self):
        line = {'product_id': self.prod_a.id, 'location_id': self.v1.location_id.id, 'expected_qty': 4, 'counted_qty': 3}
        self._gate(False)
        with self.assertRaisesRegex(UserError, 'not enabled'):
            self.v1.with_user(self.whk)._dist_apply_van_count([line], 'warehouse_count')
        self.assertEqual(self.quant.quantity, 4)

    def test_counted_by_and_applied_by(self):
        """Counted by = the user whose write set the count (van quants only; server-only field);
        cleared with the count; the confirmation flags other users' counts; Applied by separate."""
        self._gate()
        self._count(self.quant, 3, self.whk)
        self.assertEqual(self.quant.dist_counted_by_id, self.whk)
        new = self.env['stock.quant'].with_user(self.whk2).with_context(inventory_mode=True).create(
            {'product_id': self.prod_b.id, 'location_id': self.v1.location_id.id, 'inventory_quantity': 2})
        self.assertEqual(new.dist_counted_by_id, self.whk2)
        with self.assertRaisesRegex(UserError, 'recorded by the system'):
            self.quant.with_user(self.whk).with_context(inventory_mode=True).write({'dist_counted_by_id': self.whk2.id})
        with self.assertRaisesRegex(UserError, 'recorded by the system'):
            self.env['stock.quant'].with_user(self.whk).with_context(inventory_mode=True).create(
                {'product_id': self.prod_c.id, 'location_id': self.v1.location_id.id, 'inventory_quantity': 1,
                 'dist_counted_by_id': self.whk2.id})
        self.env['stock.quant']._update_available_quantity(self.prod_c, self.wh1.lot_stock_id, 5)
        wq = self.env['stock.quant'].search([('location_id', '=', self.wh1.lot_stock_id.id), ('product_id', '=', self.prod_c.id)])
        self._count(wq, 4, self.whk)
        self.assertFalse(wq.dist_counted_by_id, 'ordinary counts are not tracked')
        wizard = self.env['dist.van.count.wizard'].browse(self.v1.with_user(self.whk).action_apply_van_count()['res_id']).with_user(self.whk)
        self.assertEqual({(l.product_id, l.counted_by_id) for l in wizard.line_ids}, {(self.prod_a, self.whk), (self.prod_b, self.whk2)})
        self.assertEqual(wizard.other_counter_ids, self.whk2)
        wizard.action_confirm()
        self.assertEqual((wizard.applied_by_id, wizard.state), (self.whk, 'done'))
        self.assertEqual(set(wizard.move_ids.mapped('create_uid')), {self.whk})
        self.assertFalse(self.quant.dist_counted_by_id)                       # cleared with the applied count
        self.assertIn(self.whk2.name, self.v1.message_ids[0].body)

    def test_confirmation_snapshot_protected(self):
        """Through ordinary ORM calls (as RPC would make them): no edit of state, moves, applier or
        lines, no line creation or deletion, context defaults ignored; another user cannot use it."""
        self._gate()
        self._count(self.quant, 3, self.whk)
        Wizard = self.env['dist.van.count.wizard'].with_user(self.whk)
        wizard = Wizard.with_context(default_state='done', default_applied_by_id=self.whk2.id).create(
            {'vehicle_id': self.v1.id, 'state': 'done', 'line_ids': [(0, 0, {'counted_qty': 99})]})
        self.assertEqual((wizard.state, wizard.applied_by_id.id, wizard.line_ids.counted_qty), ('draft', False, 3.0))
        for vals in ({'state': 'done'}, {'move_ids': [(6, 0, [])]}, {'applied_by_id': self.whk.id},
                     {'lock_seq_at_open': 0}, {'line_ids': [(1, wizard.line_ids.id, {'counted_qty': 1})]}):
            with self.assertRaises(UserError, msg=str(vals)):
                wizard.write(vals)
        Line = self.env['dist.van.count.wizard.line'].with_user(self.whk)
        with self.assertRaises(UserError):
            Line.create({'wizard_id': wizard.id, 'quant_id': self.quant.id, 'counted_qty': 1})
        with self.assertRaises(UserError):
            wizard.line_ids.with_user(self.whk).write({'counted_qty': 1})
        with self.assertRaises(UserError):
            wizard.line_ids.with_user(self.whk).unlink()
        with self.assertRaises(AccessError):                                  # transient: owner only
            wizard.with_user(self.whk2).action_confirm()
        wizard.action_confirm()
        self.assertEqual(self.quant.quantity, 3)

    def test_day_link_rechecked(self):
        self._gate()
        day = self.env['dist.distributor.day'].with_user(self.sup).create({'business_day_id': self.bd.id, 'distributor_id': self.d1.id})
        self._count(self.quant, 3, self.whk)
        wizard = self.env['dist.van.count.wizard'].browse(day.with_user(self.whk).action_apply_van_count()['res_id']).with_user(self.whk)
        self.bd._dist_system().write({'state': 'closed'})  # FIXTURE-ONLY
        with self.assertRaisesRegex(UserError, 'does not accept a count'):
            wizard.action_confirm()
        self.assertEqual(self.quant.quantity, 4)

    def test_reassign_snapshot_protected(self):
        """W-02: snapshot and line identities are server-only; counted quantities stay editable."""
        self._gate()
        Wizard = self.env['dist.vehicle.reassign.wizard'].with_user(self.adm).with_context(
            default_vehicle_id=self.v1.id, default_state='done')
        defaults = Wizard.default_get(['line_ids'])
        wizard = Wizard.create({'vehicle_id': self.v1.id, 'mode': 'handover_count', 'line_ids': defaults['line_ids']})
        self.assertEqual(wizard.state, 'draft')
        line = wizard.line_ids
        for vals in ({'current_distributor_id': self.d2.id}, {'lock_seq_at_open': wizard.lock_seq_at_open + 5}, {'state': 'done'},
                     {'vehicle_id': self.v2.id}, {'line_ids': [(0, 0, {'quant_id': self.quant.id})]},
                     {'line_ids': [(2, line.id)]}, {'line_ids': [(1, line.id, {'product_id': self.prod_b.id})]}):
            with self.assertRaises(UserError, msg=str(vals)):
                wizard.write(vals)
        wizard.write({'vehicle_id': self.v1.id, 'line_ids': [(1, line.id, {'counted_qty': 2, 'quant_id': line.quant_id.id})]})
        wizard.write({'new_distributor_id': self.d3.id})
        with self.assertRaises(UserError):
            line.write({'location_id': self.wh1.lot_stock_id.id})
        with self.assertRaises(UserError):
            line.unlink()
        with self.assertRaises(UserError):
            self.env['dist.vehicle.reassign.wizard.line'].with_user(self.adm).create({'wizard_id': wizard.id, 'quant_id': self.quant.id})
        other_adm = new_test_user(self.env, login='dist_adm_other', groups='dist_van_sales.group_dist_admin')
        with self.assertRaises(AccessError):                                  # only the opener confirms
            wizard.with_user(other_adm).action_confirm()
        wizard.action_confirm()
        self.assertEqual((self.quant.quantity, self.v1.distributor_id), (2.0, self.d3))

    def test_van_count_view(self):
        """The van list has no Apply / Apply All controls and offers Apply van count; the standard
        Physical Inventory view is unchanged."""
        arch = self.env['stock.quant'].get_view(self.env.ref('dist_van_sales.view_stock_quant_van_count').id, 'tree')['arch']
        self.assertNotIn('js_class="inventory_report_list"', arch)
        self.assertIn('action_dist_apply_van_count_from_list', arch)
        self.assertNotIn('string="Apply"', arch.split('</header>')[0])
        std = self.env['stock.quant'].get_view(self.env.ref('stock.view_stock_quant_tree_inventory_editable').id, 'tree')['arch']
        self.assertIn('inventory_report_list', std)
        action = self.v1.with_user(self.whk).action_count_van()
        self.assertEqual(action['view_id'], self.env.ref('dist_van_sales.view_stock_quant_van_count').id)
        self._gate()
        self._count(self.quant, 3, self.whk)
        res = self.env['stock.quant'].with_user(self.whk).with_context(dist_vehicle_id=self.v1.id).action_dist_apply_van_count_from_list()
        self.assertEqual(res['res_model'], 'dist.van.count.wizard')
