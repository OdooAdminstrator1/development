from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from .common import DistOpsCommon


@tagged('post_install', '-at_install')
class TestVehicleFollowup(DistOpsCommon):
    """Vehicle follow-up (assignment 15): W-02 zero stock (FR-VEH-05/06/07/09, BR-17, SDD-17,
    L-ACT-17, SE-05), archive (FR-VEH-03, BR-42, SE-03) and home-warehouse change (FR-VEH-04,
    SE-03). Handover count stays unavailable (A-17)."""

    def _rows(self, vehicle=None, distributor=None):
        dom = [('assignment_type', '=', 'vehicle')]
        if vehicle:
            dom.append(('vehicle_id', '=', vehicle.id))
        if distributor:
            dom.append(('distributor_id', '=', distributor.id))
        return self.env['dist.assignment.history'].search(dom, order='id')

    def _assert_invariant(self):
        rows = self._rows()
        for v in rows.vehicle_id:
            self.assertLessEqual(len(rows.filtered(lambda r: r.vehicle_id == v and not r.date_to)), 1, v.name)
        for d in rows.distributor_id:
            self.assertLessEqual(len(rows.filtered(lambda r: r.distributor_id == d and not r.date_to)), 1, d.name)

    def _empty(self, vehicle):
        for product, qty in vehicle._dist_van_quantities().items():
            self.env['stock.quant']._update_available_quantity(product, vehicle.location_id, -qty)

    def _wizard(self, vehicle, new=None, mode='zero_stock', user=None):
        return self.env['dist.vehicle.reassign.wizard'].with_user(user or self.adm).create(
            {'vehicle_id': vehicle.id, 'new_distributor_id': new.id if new else False, 'mode': mode})

    # ------------------------------------------------------------------ rights and guards
    def test_rights(self):
        for user in (self.sup, self.whk, self.csh, self.acc, self.aud, self.whk_aud, self.dst):
            with self.assertRaises(AccessError, msg=user.login):
                self.v1.with_user(user).action_open_reassign()
            with self.assertRaises(AccessError, msg=user.login):
                self._wizard(self.v1, self.d3, user=user)
        self.assertEqual(self.v1.distributor_id, self.d1)

    def test_open_day_refuses(self):
        """TS-10 / FR-VEH-06: open or closing day of the current distributor refuses; pending allows (Q-VF-04)."""
        picking, _w = self._topup(self.whk)
        day = picking.dist_distributor_day_id
        picking.with_user(self.whk).action_cancel()
        self._empty(self.v1)
        for state in ('open', 'closing'):
            day._dist_system().write({'state': state})  # FIXTURE-ONLY
            with self.assertRaises(UserError) as cm:
                self._wizard(self.v1, self.d3).action_confirm()
            self.assertIn(day.name, str(cm.exception))
        day._dist_system().write({'state': 'pending'})  # FIXTURE-ONLY
        self._wizard(self.v1, self.d3).action_confirm()
        self.assertEqual((self.v1.distributor_id, day.vehicle_id, day.warehouse_id), (self.d3, self.v1, self.wh1))  # BR-41

    def test_target_checks(self):
        self._empty(self.v1)
        with self.assertRaises(UserError):
            self._wizard(self.v1, self.d2).action_confirm()          # D2 already has V2
        with self.assertRaises(UserError):
            self._wizard(self.v1, self.d1).action_confirm()          # same distributor
        self.d3._dist_system().write({'account_state': 'deactivated'})
        with self.assertRaises(UserError):
            self._wizard(self.v1, self.d3).action_confirm()
        self.assertEqual(self.v1.distributor_id, self.d1)

    def test_zero_stock_refused_with_stock(self):
        """FR-VEH-07 / BR-17: stock 4 → error suggesting "Handover count"."""
        with self.assertRaises(UserError) as cm:
            self._wizard(self.v1, self.d3).action_confirm()
        self.assertIn('Handover count', str(cm.exception))
        self.assertEqual((self.v1.distributor_id, len(self._rows(self.v1))), (self.d1, 1))

    def test_offsetting_quants_are_not_empty(self):
        """Q-VF-02: +2 lot L1 / −2 lot L2 of one product is not an empty van."""
        self._empty(self.v1)
        tracked = self.env['product.product'].create({'name': 'Dist lot prod', 'type': 'product', 'tracking': 'lot',
                                                      'dist_sold_by_distributors': True})
        l1, l2 = (self.env['stock.lot'].create({'name': n, 'product_id': tracked.id, 'company_id': self.c1.id}) for n in ('L1', 'L2'))
        Quant = self.env['stock.quant']
        Quant._update_available_quantity(tracked, self.v1.location_id, 2, lot_id=l1)
        Quant._update_available_quantity(tracked, self.v1.location_id, -2, lot_id=l2)
        self.assertFalse(self.v1._dist_van_quantities())               # per-product display total is zero
        with self.assertRaises(UserError):
            self._wizard(self.v1, self.d3).action_confirm()

    def test_handover_count_gated(self):
        """Handover count is wired to SE-06 but gated until the supervisor review (assignment 16)."""
        from odoo.addons.dist_van_sales.models import van_count as se06
        with patch.object(se06, 'VAN_COUNT_APPLY_ENABLED', False), self.assertRaises(UserError) as cm:
            self._wizard(self.v1, self.d3, mode='handover_count').action_confirm()
        self.assertIn('not enabled', str(cm.exception))

    # ------------------------------------------------------------------ history (FR-VEH-09, DEC-104)
    def test_reassign_a_to_b(self):
        self._empty(self.v1)
        old_row = self._rows(self.v1)
        before = (old_row.changed_by_id, old_row.handover_mode, old_row.date_from)
        self._wizard(self.v1, self.d3).action_confirm()
        old_row.invalidate_recordset()
        new_row = self._rows(self.v1) - old_row
        self.assertEqual((old_row.changed_by_id, old_row.handover_mode, old_row.date_from), before)  # preserved
        self.assertTrue(old_row.date_to)
        self.assertEqual((new_row.distributor_id, new_row.date_from, new_row.date_to, new_row.changed_by_id,
                          new_row.handover_mode), (self.d3, old_row.date_to, False, self.adm, 'zero_stock'))
        self.assertEqual((self.v1.distributor_id, self.d1.vehicle_id, self.d3.vehicle_id), (self.d3, self.env['dist.vehicle'], self.v1))
        self.assertIn('Reassigned from', self.v1.message_ids[0].body)
        self._assert_invariant()

    def test_unassign_then_assign(self):
        self._empty(self.v1)
        self._wizard(self.v1).action_confirm()
        rows = self._rows(self.v1)
        self.assertEqual((len(rows), bool(rows.date_to), self.v1.distributor_id.id), (1, True, False))
        note = self.v1.message_ids[0].body
        self.assertIn('Unassigned from', note)
        self.assertIn(self.adm.name, note)
        self._wizard(self.v1, self.d1).action_confirm()                    # unassigned → B: nothing to close
        rows = self._rows(self.v1)
        self.assertEqual((len(rows), rows[-1].distributor_id, rows[-1].date_to), (2, self.d1, False))
        self._assert_invariant()

    def test_replay_and_stale(self):
        self._empty(self.v1)
        stale = self._wizard(self.v1, self.d3)
        wiz = self._wizard(self.v1)
        wiz.action_confirm()
        with self.assertRaises(UserError):
            wiz.action_confirm()
        with self.assertRaises(UserError) as cm:
            stale.action_confirm()
        self.assertIn('assignment changed', str(cm.exception))
        self.assertEqual(len(self._rows(self.v1)), 1)
        forged = self.env['dist.vehicle.reassign.wizard'].with_user(self.adm).create({   # client snapshot ignored
            'vehicle_id': self.v1.id, 'new_distributor_id': self.d3.id, 'current_distributor_id': self.d1.id, 'state': 'done'})
        self.assertEqual((forged.current_distributor_id.id, forged.state), (False, 'draft'))

    def test_rollback_on_later_failure(self):
        self._empty(self.v1)
        rows_before = self._rows(self.v1).read(['date_to'])
        wiz = self._wizard(self.v1, self.d3)
        with patch.object(type(self.env['dist.vehicle']), 'message_post', side_effect=RuntimeError('boom')):
            with self.assertRaises(RuntimeError), self.env.cr.savepoint():
                wiz.action_confirm()
        self.env.invalidate_all()
        self.assertEqual(self._rows(self.v1).read(['date_to']), rows_before)
        self.assertEqual(self.v1.distributor_id, self.d1)

    def test_history_inconsistency_reported(self):
        """No silent repair: a vehicle assigned without an open history row is refused."""
        self._empty(self.v2)
        self._rows(self.v2).sudo().write({'date_to': fields.Datetime.now()})  # FIXTURE-ONLY
        with self.assertRaises(UserError) as cm:
            self._wizard(self.v2, self.d3).action_confirm()
        self.assertIn('inconsistent', str(cm.exception))

    # ------------------------------------------------------------------ archive (FR-VEH-03, BR-42)
    def test_archive(self):
        for user in (self.sup, self.whk):
            with self.assertRaises(AccessError):
                self.v1.with_user(user).action_archive()
        self.env['stock.quant']._update_available_quantity(self.prod_a, self.v1.location_id, -3)  # 1 unit left
        with self.assertRaises(UserError) as cm:
            self.v1.with_user(self.adm).action_archive()
        self.assertIn('zero stock', str(cm.exception))
        self._empty(self.v1)
        with self.assertRaises(UserError) as cm:                       # still assigned (Q-VF-03, DEC-107)
            self.v1.with_user(self.adm).action_archive()
        self.assertIn('is assigned to Dist One; unassign it', str(cm.exception))
        self._wizard(self.v1).action_confirm()
        other = self.v2.location_id
        self.v1.with_user(self.adm).action_archive()
        self.assertEqual((self.v1.active, self.v1.location_id.active, other.active), (False, False, True))
        with self.assertRaises(UserError):
            self.v1.with_user(self.adm).action_unarchive()

    def test_archive_refused_with_unposted_day(self):
        picking, _w = self._topup(self.whk)
        picking.with_user(self.whk).action_cancel()
        day = picking.dist_distributor_day_id
        day._dist_system().write({'state': 'pending'})  # FIXTURE-ONLY
        self._empty(self.v1)
        self._wizard(self.v1).action_confirm()
        with self.assertRaises(UserError):
            self.v1.with_user(self.adm).action_archive()
        self.assertTrue(self.v1.active)

    # ------------------------------------------------------------------ home warehouse (FR-VEH-04)
    def test_home_warehouse_change(self):
        with self.assertRaises(AccessError):
            self.v1.with_user(self.sup).write({'home_warehouse_id': self.wh2.id})
        with self.assertRaises(UserError) as cm:                       # stock 4
            self.v1.with_user(self.adm).write({'home_warehouse_id': self.wh2.id})
        self.assertIn('zero stock', str(cm.exception))
        picking, _w = self._topup(self.whk)
        picking.with_user(self.whk).action_cancel()
        day = picking.dist_distributor_day_id
        self._empty(self.v1)
        with self.assertRaises(UserError) as cm:                       # open day
            self.v1.with_user(self.adm).write({'home_warehouse_id': self.wh2.id})
        self.assertIn(day.name, str(cm.exception))
        day._dist_system().write({'state': 'pending'})  # FIXTURE-ONLY
        with self.assertRaises(UserError):                             # uninitialized target configuration
            self.v1.with_user(self.adm).write({'home_warehouse_id': self.wh4.id})
        self.v1.with_user(self.adm).write({'home_warehouse_id': self.wh2.id})
        self.assertEqual((self.v1.home_warehouse_id, self.v1.location_id.location_id), (self.wh2, self.cfg2.vehicles_view_location_id))
        self.assertEqual((day.warehouse_id, day.vehicle_location_id), (self.wh1, self.v1.location_id))  # BR-41
        self.assertNotIn(self.v1, self.env['dist.vehicle'].with_user(self.whk).search([]))           # RR-04b follows
