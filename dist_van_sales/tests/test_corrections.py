"""W-06 corrections after Business Day close (FR-COR-01 … 05, FR-BD-06 "Corrections", §8.5, DEC-115 D-16).

FR-COR-03 (each type), FR-COR-04 (both links), FR-COR-05 (closed BD unchanged), BR-05, INT-ODOO-01 (correction
transfer), INT-ODOO-02 (count corrections).

FIXTURE-ONLY: the corrected Business Day is moved to yesterday and marked closed directly, so that today's BD can
open as the hosting BD. The real close and the credit-note path on a real closed day are in
``TestAcceptanceScenarios.test_ts12_corrections_after_close``.
"""
from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged

from .common import DistOpsCommon


class CorrectionsCommon(DistOpsCommon):
    """The closed and hosting Business Days and the W-06 helpers (no test of its own)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.closed = cls.bd
        cls.env.cr.execute('UPDATE dist_business_day SET date = date - 1 WHERE id = %s', [cls.closed.id])  # FIXTURE-ONLY
        cls.closed.invalidate_recordset()
        cls.closed._dist_system().write({'state': 'closed'})                                               # FIXTURE-ONLY
        cls.hosting = cls.env['dist.business.day'].browse(
            cls.env['dist.business.day'].with_user(cls.sup).action_open_today()['res_id'])
        cls.misc = cls.env['account.journal'].search([('type', '=', 'general'), ('company_id', '=', cls.c1.id)], limit=1) \
            or cls.env['account.journal'].create({'name': 'Misc', 'type': 'general', 'code': 'DMSC', 'company_id': cls.c1.id})
        cls.env['stock.quant']._update_available_quantity(cls.prod_a, cls.wh1.lot_stock_id, 20)
        cls.reason = cls.env['dist.scrap.reason'].search([], limit=1) or cls.env['dist.scrap.reason'].create(
            {'name': 'Broken', 'code': 'BRK'})

    def _wizard(self, user, kind=None, **vals):
        wizard = self.closed.with_user(user).action_record_correction()
        record = self.env['dist.correction.wizard'].with_user(user).browse(wizard['res_id'])
        if kind:
            record.write(dict(vals, correction_type=kind))
        return record

    def _snapshot(self):
        bd = self.closed
        bd.invalidate_recordset()
        return (bd.state, bd.date, bd.write_date, bd.closed_on, bd.dist_lock_seq,
                tuple(bd.distributor_day_ids.mapped('state')), tuple(bd.sale_order_ids.ids))



@tagged('post_install', '-at_install')
class TestCorrections(CorrectionsCommon):

    # ------------------------------------------------------------------ rights and guards
    def test_types_per_role(self):
        """§8.5 / FR-COR-01 (DEC-115): W-06 offers only the caller's types; other roles are refused; an open BD has
        no Record correction; FR-COR-02 hosting default = the latest open BD."""
        expected = {self.sup: {'extra_so', 'transfer', 'scrap'}, self.whk: {'transfer', 'scrap', 'van_count'},
                    self.acc: {'credit_note', 'money'}, self.adm: {'extra_so', 'transfer', 'scrap', 'van_count'}}
        for user, types in expected.items():
            wizard = self._wizard(user)
            self.assertEqual({code for code, _label in wizard._selection_types()}, types, user.login)
            self.assertEqual(wizard.hosting_day_id, self.hosting)
        for user in (self.csh, self.aud, self.d1.user_id):
            with self.assertRaises(AccessError, msg=user.login):
                self.env['dist.correction.wizard'].with_user(user).create({'correction_of_day_id': self.closed.id})
        with self.assertRaisesRegex(UserError, 'only for a closed Business Day'):
            self.env['dist.correction.wizard'].with_user(self.sup).create({'correction_of_day_id': self.hosting.id})
        with self.assertRaises(ValueError):                                     # not offered to WHK: refused value
            self._wizard(self.whk, 'extra_so', warehouse_id=self.wh1.id)
        # L-VIEW-02 / FR-BD-06: Record correction and Corrections on the BD form, Record correction for its roles only
        view = self.env.ref('dist_van_sales.view_dist_business_day_form').id
        for user, visible in ((self.sup, True), (self.whk, True), (self.acc, True), (self.csh, False), (self.aud, False)):
            arch = self.env['dist.business.day'].with_user(user).get_view(view)['arch']
            self.assertEqual('action_record_correction' in arch, visible, user.login)
            self.assertIn('action_open_corrections', arch)

    def test_no_open_business_day(self):
        """FR-COR-02: no open BD → error."""
        self.hosting._dist_system().write({'state': 'closed'})                      # FIXTURE-ONLY
        with self.assertRaisesRegex(UserError, 'No open Business Day can host the correction'):
            self.closed.with_user(self.sup).action_record_correction()

    def test_links_set_by_w06_only(self):
        """X-09, X-10, X-15, X-23, X-24: the correction links cannot be set outside W-06."""
        cases = [
            ('stock.picking', self.whk, {'picking_type_id': self.wh1.int_type_id.id, 'location_id': self.wh1.lot_stock_id.id,
                                         'location_dest_id': self.v1.location_id.id}),
            ('stock.scrap', self.whk, {'product_id': self.prod_a.id, 'scrap_qty': 1, 'location_id': self.wh1.lot_stock_id.id}),
            ('sale.order', self.sup, {'partner_id': self.customer.id}),
            ('account.move', self.acc, {'move_type': 'entry', 'journal_id': self.misc.id}),
        ]
        for model, user, vals in cases:
            with self.subTest(model=model), self.assertRaises(UserError):
                self.env[model].with_user(user).create(dict(vals, dist_correction_of_day_id=self.closed.id))
        with self.assertRaises(UserError):
            self.env['stock.move'].search([], limit=1).with_user(self.whk).write({'dist_correction_of_day_id': self.closed.id})

    # ------------------------------------------------------------------ types
    def test_extra_sales_order(self):
        """D-16a: an ordinary draft SO on the Distribution Customer, linked to both days, lines editable, not a Day SO
        of the hosting BD; a warehouse outside the supervisor's scope is refused; nothing changes on the closed BD."""
        before = self._snapshot()
        action = self._wizard(self.sup, 'extra_so', warehouse_id=self.wh1.id, reason='missed sale').action_confirm()
        order = self.env['sale.order'].browse(action['res_id'])
        self.assertEqual((order.state, order.partner_id, order.dist_is_day_so, order.dist_business_day_id,
                          order.dist_correction_of_day_id, order.warehouse_id),
                         ('draft', self.customer, False, self.hosting, self.closed, self.wh1))
        order.with_user(self.sup).write({'order_line': [(0, 0, {'product_id': self.prod_a.id, 'product_uom_qty': 2})]})
        self.assertEqual(len(order.order_line), 1)
        self.assertNotIn(order, self.hosting.sale_order_ids)
        self.assertIn(order, self.closed.with_user(self.sup).correction_sale_order_ids)
        self.assertFalse(order.copy().dist_correction_of_day_id)
        with self.assertRaises(AccessError):
            self._wizard(self.sup, 'extra_so', warehouse_id=self.wh2.id).action_confirm()
        self.assertEqual(self._snapshot(), before)

    def test_transfer_and_scrap(self):
        """D-16c: draft internal transfer (kind correction) between stock and a van of one warehouse, validated by WHK;
        draft scrap of a van location keeps the reason and SUP validation."""
        action = self._wizard(self.whk, 'transfer', warehouse_id=self.wh1.id, location_id=self.wh1.lot_stock_id.id,
                              location_dest_id=self.v1.location_id.id).action_confirm()
        picking = self.env['stock.picking'].browse(action['res_id'])
        self.assertEqual((picking.state, picking.dist_transfer_kind, picking.dist_business_day_id,
                          picking.dist_correction_of_day_id), ('draft', 'correction', self.hosting, self.closed))
        with self.assertRaisesRegex(UserError, 'internal locations of'):
            self._wizard(self.whk, 'transfer', warehouse_id=self.wh1.id, location_id=self.wh2.lot_stock_id.id,
                         location_dest_id=self.v1.location_id.id).action_confirm()
        action = self._wizard(self.whk, 'scrap', warehouse_id=self.wh1.id, location_id=self.v1.location_id.id,
                              product_id=self.prod_a.id, quantity=1, scrap_reason_ids=[(6, 0, self.reason.ids)]).action_confirm()
        scrap = self.env['stock.scrap'].browse(action['res_id'])
        self.assertEqual((scrap.state, scrap.dist_business_day_id, scrap.dist_correction_of_day_id, scrap.dist_distributor_day_id),
                         ('draft', self.hosting, self.closed, self.env['dist.distributor.day']))
        with self.assertRaises(AccessError):
            scrap.with_user(self.whk).action_validate()                          # van scrap: SUP/ADM validate
        scrap.with_user(self.sup).action_validate()
        self.assertEqual(scrap.state, 'done')
        corrections = self.closed.with_user(self.whk)
        self.assertEqual((corrections.correction_picking_ids, corrections.correction_scrap_ids), (picking, scrap))

    def test_van_count_correction(self):
        """D-16d = B: a van count correction reuses SE-06 (WHK, the van's scope and stock limits); its moves carry X-24
        and appear in the closed BD's computed correction_move_ids; nothing is written on the closed BD."""
        before = self._snapshot()
        quant = self.env['stock.quant'].search([('location_id', '=', self.v1.location_id.id), ('product_id', '=', self.prod_a.id)])
        quant.with_user(self.whk).with_context(inventory_mode=True).inventory_quantity = quant.quantity - 1
        with self.assertRaisesRegex(UserError, 'closed and the hosting Business Day only'):
            self.env['dist.van.count.wizard'].with_user(self.whk).create({'vehicle_id': self.v1.id,
                                                                         'correction_of_day_id': self.closed.id})
        action = self._wizard(self.whk, 'van_count', vehicle_id=self.v1.id).action_confirm()
        count = self.env['dist.van.count.wizard'].with_user(self.whk).browse(action['res_id'])
        self.assertEqual((count.correction_of_day_id, count.hosting_day_id), (self.closed, self.hosting))
        count.action_confirm()
        self.assertTrue(count.move_ids)
        self.assertEqual(set(count.move_ids.mapped('dist_correction_of_day_id')), {self.closed})
        self.assertEqual(self.closed.with_user(self.whk).correction_move_ids, count.move_ids)
        self.assertEqual(self._snapshot(), before)

    def test_warehouse_count_correction(self):
        """D-16d: a warehouse-stock count correction needs the standard inventory-manager right (no new authority);
        WHK without it is not offered the type; the moves carry X-24; van locations are refused."""
        manager = new_test_user(self.env, login='dist_whk_mgr', groups='dist_van_sales.group_dist_keeper,stock.group_stock_manager')
        manager.dist_allowed_warehouse_ids = [(6, 0, self.wh1.ids)]
        self.assertNotIn('warehouse_count', {c for c, _l in self._wizard(self.whk)._selection_types()})
        with self.assertRaises(ValueError):
            self._wizard(self.whk, 'warehouse_count', warehouse_id=self.wh1.id, location_id=self.wh1.lot_stock_id.id)
        quant = self.env['stock.quant'].search([('location_id', '=', self.wh1.lot_stock_id.id), ('product_id', '=', self.prod_a.id)])
        quant.with_user(manager).with_context(inventory_mode=True).inventory_quantity = quant.quantity + 2
        self._wizard(manager, 'warehouse_count', warehouse_id=self.wh1.id, location_id=self.wh1.lot_stock_id.id).action_confirm()
        moves = self.env['stock.move'].search([('dist_correction_of_day_id', '=', self.closed.id)])
        self.assertEqual((len(moves), moves.product_qty, moves.state), (1, 2.0, 'done'))
        with self.assertRaisesRegex(UserError, 'van count correction'):
            self._wizard(manager, 'warehouse_count', warehouse_id=self.wh1.id, location_id=self.v1.location_id.id).action_confirm()

    def test_money_correction(self):
        """D-16e = option 2: ACC records a draft standard journal entry linked to the hosting and the closed BD; the
        closed BD's payments and collections are untouched; the entry is listed under Corrections for ACC only."""
        before = self._snapshot()
        with self.assertRaisesRegex(UserError, 'give the reason'):
            self._wizard(self.acc, 'money', journal_id=self.misc.id).action_confirm()
        action = self._wizard(self.acc, 'money', journal_id=self.misc.id, reason='cash counted twice').action_confirm()
        entry = self.env['account.move'].browse(action['res_id'])
        self.assertEqual((entry.move_type, entry.state, entry.dist_business_day_id, entry.dist_correction_of_day_id),
                         ('entry', 'draft', self.hosting, self.closed))
        self.assertIn('cash counted twice', entry.ref)
        self.assertEqual(self.closed.with_user(self.acc).correction_account_move_ids, entry)
        self.assertEqual(self._snapshot(), before)
