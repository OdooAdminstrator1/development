"""Day SO lifecycle decisions of DEC-115: D-14 header lock (SM-06-G3), D-12 no revival (SM-06-G5), D-15 delivery
guards and returns (SM-06-G6), including partial deliveries, backorders and returns against Business Day close."""
from odoo.exceptions import UserError
from odoo.tests import tagged

from .test_step6 import CLOSE, ENABLED, Step6Common


@tagged('post_install', '-at_install')
class TestDaySoLifecycle(Step6Common):

    def setUp(self):
        super().setUp()
        for patcher in (CLOSE, ENABLED):
            patcher.start()
            self.addCleanup(patcher.stop)
        self._sale(3)
        self._clear()
        self._create_day_so()
        self.order = self.day.sale_order_id

    def _confirmed_delivery(self):
        self.order.with_user(self.sup).action_confirm()
        delivery = self.order.picking_ids
        delivery.with_user(self.whk).action_assign()
        return delivery

    def _partial(self, picking, qty, keep_backorder):
        picking = picking.with_user(self.whk)
        picking.move_ids.quantity = qty
        picking.move_ids.picked = True
        ctx = {'skip_backorder': True}
        if not keep_backorder:
            ctx['picking_ids_not_to_backorder'] = picking.ids
        return picking.with_context(**ctx).button_validate()

    def _return(self, picking, qty=1):
        wizard = self.env['stock.return.picking'].with_user(self.whk).with_context(
            active_id=picking.id, active_ids=picking.ids, active_model='stock.picking').create({})
        wizard.product_return_moves.quantity = qty
        return self.env['stock.picking'].browse(wizard.create_returns()['res_id'])

    def test_d14_header_locked(self):
        """SM-06-G3 (D-14): warehouse, customer, company and pricelist of a Day SO are refused on the server for SUP
        and ADM; the same value is accepted; an ordinary SO keeps the standard behaviour."""
        other_partner = self.env['res.partner'].create({'name': 'Other customer'})
        other_pricelist = self.env['product.pricelist'].create({'name': 'Other', 'currency_id': self.order.currency_id.id})
        for user in (self.sup, self.adm):
            order = self.order.with_user(user)
            for vals in ({'warehouse_id': self.wh2.id}, {'partner_id': other_partner.id},
                         {'pricelist_id': other_pricelist.id}, {'company_id': self.c2.id}):
                with self.subTest(user=user.login, vals=vals), self.env.cr.savepoint(), \
                        self.assertRaisesRegex(UserError, 'are locked'):
                    order.write(vals)
            order.write({'partner_id': self.order.partner_id.id, 'note': 'kept'})       # unchanged values pass
        ordinary = self.env['sale.order'].with_user(self.sup).create({'partner_id': self.customer.id, 'warehouse_id': self.wh1.id})
        ordinary.write({'partner_id': other_partner.id, 'pricelist_id': other_pricelist.id})
        arch = self.env['sale.order'].with_user(self.sup).get_view(self.env.ref('sale.view_order_form').id)['arch']
        self.assertIn("dist_is_day_so or state in ['cancel', 'sale']", arch)

    def test_d12_no_revival(self):
        """SM-06-G5 (D-12): a cancelled Day SO cannot be reset or deleted; a copy is an ordinary SO without the
        distribution links; the Cleared days are posted again with Create Day SO."""
        self.order.with_user(self.sup).action_cancel()
        with self.assertRaisesRegex(UserError, 'cannot be reset'):
            self.order.with_user(self.sup).action_draft()
        with self.assertRaisesRegex(UserError, 'cannot be deleted'):
            self.order.with_user(self.adm).unlink()
        copy = self.order.with_user(self.sup).copy()
        self.assertEqual((copy.dist_is_day_so, copy.dist_business_day_id.id, copy.dist_distributor_day_ids.ids,
                          copy.dist_correction_of_day_id.id), (False, False, [], False))
        self.assertEqual(self.day.state, 'cleared')
        self._create_day_so()
        self.assertTrue(self.day.sale_order_id and self.day.sale_order_id not in (self.order, copy))

    def test_d15_delivery_not_cancelled_or_deleted(self):
        """SM-06-G6 (D-15): the Day SO delivery and its moves cannot be cancelled or deleted, also by ADM."""
        delivery = self._confirmed_delivery()
        for user in (self.whk, self.adm):
            with self.assertRaisesRegex(UserError, 'cannot be cancelled'), self.env.cr.savepoint():
                delivery.with_user(user).action_cancel()
            with self.assertRaisesRegex(UserError, 'cannot be cancelled'), self.env.cr.savepoint():
                delivery.move_ids.with_user(user)._action_cancel()
            with self.assertRaisesRegex(UserError, 'cannot be deleted'), self.env.cr.savepoint():
                delivery.with_user(user).unlink()
        self.assertEqual(delivery.state, 'assigned')

    def test_d15_no_backorder_refused_partial_keeps_backorder_and_blocks_close(self):
        """SM-06-G6 (D-15): validating without a backorder (which cancels the rest) is refused; a partial delivery
        leaves a backorder that blocks close until it is delivered."""
        delivery = self._confirmed_delivery()
        with self.assertRaisesRegex(UserError, 'cannot be cancelled'), self.env.cr.savepoint():
            self._partial(delivery, 1, keep_backorder=False)
        self.env.invalidate_all()
        self._partial(delivery, 1, keep_backorder=True)
        backorder = self.order.picking_ids - delivery
        self.assertEqual((delivery.state, len(backorder), backorder.state != 'done'), ('done', 1, True))
        with self.assertRaisesRegex(UserError, 'Delivery %s of %s is not done' % (backorder.name, self.order.name)):
            self.bd.with_user(self.sup).action_close()
        with self.assertRaisesRegex(UserError, 'cannot be cancelled'), self.env.cr.savepoint():
            backorder.with_user(self.whk).action_cancel()
        self._deliver(self.order)
        self.bd.with_user(self.sup).action_close()
        self.assertEqual(self.bd.state, 'closed')

    def test_d15_returns_open_then_refused_after_close(self):
        """SM-06-G6 (D-15): a return of a Day SO delivery works while the BD is open; a draft return blocks close
        until done or cancelled; after close a return is refused (correction workflow)."""
        delivery = self._confirmed_delivery()
        self._deliver(self.order)
        ret = self._return(delivery, 1)
        self.assertEqual(ret.return_id, delivery)
        with self.assertRaisesRegex(UserError, 'is not done'):
            self.bd.with_user(self.sup).action_close()
        self._validate(ret)
        self.assertEqual(ret.state, 'done')
        draft = self._return(delivery, 1)
        draft.with_user(self.whk).action_cancel()                       # a return may be cancelled
        self.bd.with_user(self.sup).action_close()
        with self.assertRaisesRegex(UserError, 'is closed; record the return as a correction'):
            self._return(delivery, 1)
