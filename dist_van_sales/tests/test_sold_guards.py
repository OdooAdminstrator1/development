from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from odoo.addons.dist_van_sales.models.dist_pre_invoice import DistSyncError
from .test_step4 import Step4Common


@tagged('post_install', '-at_install')
class TestSoldTransferGuards(Step4Common):
    """S-3 (assignment 18): the sold transfer moves exactly the non-cancelled pre-invoice totals and
    only in full; users keep the standard operations needed for a legitimate full validation."""

    def setUp(self):
        super().setUp()
        self.inv = self._sale(3)
        self.day.with_user(self.whk).action_start_closing()
        self.sold = self._sold()
        self.move = self.sold.move_ids

    def test_protected_fields_and_lifecycle(self):
        for user in (self.whk, self.sup, self.adm):
            p, m = self.sold.with_user(user), self.move.with_user(user)
            refused = {
                'demand': lambda: m.write({'product_uom_qty': 1}),
                'product': lambda: m.write({'product_id': self.prod_b.id}),
                'destination': lambda: m.write({'location_dest_id': self.wh1.lot_stock_id.id}),
                'picking locations': lambda: p.write({'location_dest_id': self.wh1.lot_stock_id.id}),
                'operation type': lambda: p.write({'picking_type_id': self.wh1.out_type_id.id}),
                'demand via picking': lambda: p.write({'move_ids': [(1, self.move.id, {'product_uom_qty': 1})]}),
                'add line via picking': lambda: p.write({'move_ids': [(0, 0, {
                    'name': 'x', 'product_id': self.prod_b.id, 'product_uom_qty': 1, 'product_uom': self.prod_b.uom_id.id,
                    'location_id': self.v1.location_id.id, 'location_dest_id': self.cfg1.delivery_location_id.id})]}),
                'add move': lambda: self.env['stock.move'].with_user(user).create({
                    'name': 'x', 'picking_id': self.sold.id, 'product_id': self.prod_b.id, 'product_uom_qty': 1,
                    'product_uom': self.prod_b.uom_id.id, 'location_id': self.v1.location_id.id,
                    'location_dest_id': self.cfg1.delivery_location_id.id}),
                'remove line': lambda: p.write({'move_ids': [(2, self.move.id)]}),
                'delete move': lambda: m.unlink(),
                'cancel move': lambda: m._action_cancel(),
                'cancel transfer': lambda: p.action_cancel(),
                'delete transfer': lambda: p.unlink(),
            }
            for label, call in refused.items():
                with self.subTest(user=user.login, action=label), self.assertRaises(UserError), self.env.cr.savepoint():
                    call()
        self.assertEqual((self.sold.state, self.move.product_uom_qty, self.move.location_dest_id),
                         ('assigned', 3.0, self.cfg1.delivery_location_id))

    def test_partial_validation_refused(self):
        """Partial quantities: button_validate, the backorder wizard (create or no backorder) and a
        direct move completion are all refused; nothing is moved."""
        sold = self.sold.with_user(self.whk)
        self.move.with_user(self.whk).quantity = 2
        self.move.with_user(self.whk).picked = True
        with self.assertRaisesRegex(UserError, 'in full'), self.env.cr.savepoint():
            sold.button_validate()
        for method in ('process', 'process_cancel_backorder'):
            wizard = self.env['stock.backorder.confirmation'].with_user(self.whk).with_context(
                button_validate_picking_ids=sold.ids).create({'pick_ids': [(6, 0, sold.ids)]})
            with self.subTest(method), self.assertRaisesRegex(UserError, 'in full'), self.env.cr.savepoint():
                getattr(wizard, method)()
        with self.assertRaisesRegex(UserError, 'in full'), self.env.cr.savepoint():
            self.move.with_user(self.whk)._action_done()
        self.assertEqual((self.sold.state, self._on_hand()), ('assigned', 4.0))
        self.assertFalse(self.env['stock.picking'].search([('backorder_id', '=', self.sold.id)]))

    def test_full_validation_with_lots(self):
        """A lot-tracked sale: the keeper picks the lot in the detailed operations and validates in full."""
        tracked = self.env['product.product'].create({'name': 'Dist lot sold', 'type': 'product', 'tracking': 'lot',
                                                      'dist_sold_by_distributors': True})
        lot = self.env['stock.lot'].create({'name': 'S1', 'product_id': tracked.id, 'company_id': self.c1.id})
        self.env['stock.quant']._update_available_quantity(tracked, self.v1.location_id, 5, lot_id=lot)
        day2 = self.env['dist.distributor.day'].with_user(self.adm).create({'business_day_id': self.bd.id, 'distributor_id': self.d2.id})
        self.env['stock.quant']._update_available_quantity(tracked, self.v2.location_id, 5, lot_id=lot)
        type(self).n += 1
        self.env['dist.pre.invoice']._dist_create_from_sync(day2, {
            'client_uuid': 'lot-%s' % self.n, 'retailer_id': self.rt_r2.id, 'date_sale': fields.Datetime.now(),
            'lines': [{'product_id': tracked.id, 'qty_entered': 2, 'price_unit_base': 1.0}]})
        day2.with_user(self.adm).action_start_closing()
        sold = self._sold(day2).with_user(self.adm)
        sold.action_assign()
        self.assertEqual(sold.move_line_ids.lot_id, lot)
        sold.move_ids.picked = True
        sold.button_validate()
        self.assertEqual(sold.state, 'done')

    def test_detailed_operation_direction(self):
        line = self.sold.move_line_ids.with_user(self.whk)
        with self.assertRaisesRegex(UserError, 'van to the Delivery'), self.env.cr.savepoint():
            line.write({'location_dest_id': self.wh1.lot_stock_id.id})
        line.invalidate_recordset()
        line.write({'quantity': 3})                                   # standard detailed operation
        self.sold.with_user(self.whk).button_validate()
        self.assertEqual((self.sold.state, self._on_hand()), ('done', 1.0))

    def test_mismatch_with_pre_invoices_refused(self):
        """A sold transfer that no longer equals the non-cancelled pre-invoices cannot be validated."""
        self.inv._dist_system().write({'state': 'cancelled'})  # FIXTURE-ONLY: bypass W-04 to create a mismatch
        with self.assertRaisesRegex(UserError, 'no longer matches'):
            self._validate(self.sold)

    def test_last_sale_cancelled(self):
        """The only pre-invoice cancelled: the sold transfer is cancelled, Stock done is possible, and
        the units are sellable again at once (they never left the van)."""
        self._cancel(self.inv)
        self.assertEqual(self.sold.state, 'cancel')
        self.day.with_user(self.whk).action_stock_done()
        self.assertTrue(self.day.stock_done)
        self.assertEqual(self._available(), 4.0)

    def test_standard_return_refused(self):
        self._validate(self.sold)
        for picking in (self.sold,):
            wizard = self.env['stock.return.picking'].with_user(self.whk).with_context(
                active_id=picking.id, active_model='stock.picking').create({'picking_id': picking.id})
            with self.assertRaisesRegex(UserError, 'cancel the pre-invoice'):
                wizard.create_returns()
        self._cancel(self.inv)
        reverse = self.env['stock.picking'].search([('dist_distributor_day_id', '=', self.day.id), ('dist_transfer_kind', '=', 'sold_reverse')])
        self.assertEqual(reverse.state, 'draft')

    def test_ordinary_partial_validation_unchanged(self):
        """An ordinary internal transfer still validates partially with a backorder."""
        self.env['stock.quant']._update_available_quantity(self.prod_c, self.wh1.lot_stock_id, 5)
        dest = self.wh2.lot_stock_id
        picking = self.env['stock.picking'].create({
            'picking_type_id': self.wh1.int_type_id.id, 'location_id': self.wh1.lot_stock_id.id, 'location_dest_id': dest.id,
            'move_ids': [(0, 0, {'name': 'o', 'product_id': self.prod_c.id, 'product_uom_qty': 5, 'product_uom': self.prod_c.uom_id.id,
                                 'location_id': self.wh1.lot_stock_id.id, 'location_dest_id': dest.id})]})
        picking.action_confirm()
        picking.move_ids.quantity = 2
        picking.move_ids.picked = True
        wizard_action = picking.button_validate()
        wizard = self.env['stock.backorder.confirmation'].with_context(wizard_action['context']).create(
            {'pick_ids': [(6, 0, picking.ids)]})
        wizard.process()
        self.assertEqual(picking.state, 'done')
        self.assertTrue(self.env['stock.picking'].search([('backorder_id', '=', picking.id)]))


@tagged('post_install', '-at_install')
class TestDec108DayActions(Step4Common):
    """DEC-108 (O-6): Return to warehouse and Report damaged/lost only in Closing or Pending."""

    def test_open_day_refused_on_server(self):
        """FR-DDY-11."""
        for user in (self.whk, self.adm):
            with self.assertRaisesRegex(UserError, 'Closing or Pending'):
                self.day.with_user(user).action_return_to_wh()
        for user in (self.whk, self.sup, self.adm):
            with self.assertRaisesRegex(UserError, 'Closing or Pending'):
                self.day.with_user(user).action_report_damaged()

    def test_closing_and_pending_allowed(self):
        self.day.with_user(self.whk).action_start_closing()
        self.assertEqual(self.day.with_user(self.whk).action_report_damaged()['res_model'], 'stock.scrap')
        self.day._dist_system().write({'state': 'pending'})  # FIXTURE-ONLY (Step 5 recompute)
        self.assertEqual(self.day.with_user(self.whk).action_return_to_wh()['res_model'], 'stock.picking')
        self.day._dist_system().write({'state': 'cleared'})  # FIXTURE-ONLY
        with self.assertRaisesRegex(UserError, 'Closing or Pending'):
            self.day.with_user(self.whk).action_report_damaged()

    def test_buttons_follow_the_state(self):
        arch = self.env['dist.distributor.day'].with_user(self.whk).get_view(
            self.env.ref('dist_van_sales.view_dist_distributor_day_form').id, 'form')['arch']
        for name in ('action_return_to_wh', 'action_report_damaged'):
            segment = arch[arch.index('name="%s"' % name):]
            segment = segment[:segment.index('/>')]
            self.assertIn("state not in ('closing', 'pending')", segment, name)


@tagged('post_install', '-at_install')
class TestSyncContractReview(Step4Common):
    """Assignment 18 item 4: the staged services follow the INT-API-12/13/14 validation order and
    error codes of SRS Part 11 (no API caller exists yet)."""

    def _raw(self, **over):
        type(self).n += 1
        vals = {'client_uuid': 'c-%s-%s' % (self.id(), self.n), 'retailer_id': self.rt1.id, 'date_sale': fields.Datetime.now(),
                'lines': [{'product_id': self.prod_a.id, 'qty_entered': 1, 'price_unit_base': self.price_a}]}
        vals.update(over)
        return vals

    def _create(self, day=None, **over):
        return self.env['dist.pre.invoice']._dist_create_from_sync(day or self.day, self._raw(**over))

    def test_codes_and_order(self):
        cases = {
            'INVALID_LINE': dict(lines=[]),
            'PRODUCT_NOT_ALLOWED': dict(lines=[{'product_id': self.prod_c.id, 'qty_entered': 1, 'price_unit_base': 1}]),
            'INVALID_PACKAGING': dict(lines=[{'product_id': self.prod_a.id, 'packaging_id': self.carton.id, 'qty_entered': 1,
                                              'price_unit_base': 1}]),
            'INSUFFICIENT_VAN_STOCK': dict(lines=[{'product_id': self.prod_a.id, 'qty_entered': 9, 'price_unit_base': 1}]),
            'INVALID_PAYMENT': dict(amount_paid_at_sale=10 ** 6),
        }
        for code, over in cases.items():
            with self.subTest(code), self.assertRaisesRegex(DistSyncError, code), self.env.cr.savepoint():
                self._create(**over)
        with self.assertRaisesRegex(DistSyncError, 'INVALID_LINE'), self.env.cr.savepoint():
            self._create(lines=[{'product_id': self.prod_a.id, 'qty_entered': 1, 'price_unit_base': -1}])
        self.bd._dist_system().write({'state': 'closed'})  # FIXTURE-ONLY
        with self.assertRaisesRegex(DistSyncError, 'DAY_NOT_OPEN'), self.env.cr.savepoint():
            self._create()
        self.bd._dist_system().write({'state': 'open'})
        self.day._dist_system().write({'state': 'closing'})
        with self.assertRaisesRegex(DistSyncError, 'DAY_LOCKED'):
            self._create(lines=[])                              # day checks come before line checks

    def test_retailer_and_product_eligibility(self):
        archived = self.env['dist.retailer']._dist_system().create({'name': 'Gone', 'shop_name': 'Gone', 'phone': '0911111111',
                                                                    'region_id': self.r1.id, 'active': False})
        rejected = self.env['dist.retailer']._dist_system().create({'name': 'Rej', 'shop_name': 'Rej', 'phone': '0922222222',
                                                                    'region_id': self.r1.id, 'approval_state': 'rejected'})
        own = self.env['dist.retailer']._dist_system().create({'name': 'Own', 'shop_name': 'Own', 'phone': '0933333333',
                                                               'region_id': self.r1.id, 'approval_state': 'to_approve',
                                                               'created_by_type': 'distributor', 'created_by_distributor_id': self.d1.id})
        foreign = self.env['dist.retailer']._dist_system().create({'name': 'Other', 'shop_name': 'Other', 'phone': '0944444444',
                                                                   'region_id': self.r1.id, 'approval_state': 'to_approve',
                                                                   'created_by_type': 'distributor', 'created_by_distributor_id': self.d3.id})
        for retailer in (archived, rejected, foreign):
            with self.subTest(retailer.name), self.assertRaisesRegex(DistSyncError, 'RETAILER_NOT_ALLOWED'), self.env.cr.savepoint():
                self._create(retailer_id=retailer.id)
        self.assertEqual(self._create(retailer_id=own.id).state, 'synced')
        self.prod_a.active = False
        with self.assertRaisesRegex(DistSyncError, 'PRODUCT_NOT_ALLOWED'), self.env.cr.savepoint():
            self._create()
        self.prod_a.active = True
        other_company = self.env['product.product'].create({'name': 'C2 only', 'type': 'product', 'dist_sold_by_distributors': True,
                                                            'company_id': self.c2.id})
        with self.assertRaisesRegex(DistSyncError, 'PRODUCT_NOT_ALLOWED'):
            self._create(lines=[{'product_id': other_company.id, 'qty_entered': 1, 'price_unit_base': 1}])

    def test_cancelled_item_and_duplicates(self):
        """INT-ODOO-09 / SM-03-T02: an item sent as cancelled is stored cancelled without the stock check (reason
        required); a duplicate UUID returns the own record only; rounding to the currency."""
        inv = self._create(cancelled={'reason_id': self.cancel_reason.id, 'note': 'app'},
                           lines=[{'product_id': self.prod_a.id, 'qty_entered': 99, 'price_unit_base': 1}])
        self.assertEqual((inv.state, inv.cancelled_by_type, inv.cancel_reason_id), ('cancelled', 'distributor', self.cancel_reason))
        self.assertEqual(self._available(), 4.0)
        with self.assertRaisesRegex(DistSyncError, 'INVALID_REASON'), self.env.cr.savepoint():
            self._create(cancelled={'reason_id': self.old_reason.id})
        mine = self._create()
        self.assertEqual(self.env['dist.pre.invoice']._dist_create_from_sync(self.day, self._raw(client_uuid=mine.client_uuid)), mine)
        day2 = self.env['dist.distributor.day'].with_user(self.adm).create({'business_day_id': self.bd.id, 'distributor_id': self.d2.id})
        with self.assertRaisesRegex(DistSyncError, 'NOT_FOUND'):
            self.env['dist.pre.invoice']._dist_create_from_sync(day2, self._raw(client_uuid=mine.client_uuid, retailer_id=self.rt_r2.id))
        rounding = self._create(amount_paid_at_sale=mine.currency_id.rounding / 3)
        self.assertEqual(rounding.amount_paid_at_sale, 0.0)

    def test_collection_codes(self):
        inv = self._create()
        cancelled = self._create(cancelled={'reason_id': self.cancel_reason.id})
        day2 = self.env['dist.distributor.day'].with_user(self.adm).create({'business_day_id': self.bd.id, 'distributor_id': self.d2.id})
        for label, day, invoice, amount, code in (('other seller', day2, inv, 0.5, 'NOT_FOUND'),
                                                  ('cancelled', self.day, cancelled, 0.5, 'NOT_FOUND'),
                                                  ('zero', self.day, inv, 0, 'COLLECTION_EXCEEDS_DUE'),
                                                  ('above due', self.day, inv, 99, 'COLLECTION_EXCEEDS_DUE')):
            with self.subTest(label), self.assertRaisesRegex(DistSyncError, code), self.env.cr.savepoint():
                self._collect(invoice, amount * (self.price_a or 1), day=day)
        self.day._dist_system().write({'state': 'closing'})
        with self.assertRaisesRegex(DistSyncError, 'DAY_LOCKED'):
            self._collect(inv, self.price_a)
