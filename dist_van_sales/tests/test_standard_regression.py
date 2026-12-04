from odoo.tests import Form, tagged
from odoo.tests.common import TransactionCase, new_test_user


@tagged('post_install', '-at_install')
class TestStandardRegression(TransactionCase):
    """Part 16 §16.5 item 4, NFR-MNT-01, DEC-052: with dist_van_sales installed, a normal sales
    order (confirm → deliver → invoice → pay), a receipt and a customer payment behave as standard
    for users without any distribution role and for a Supervisor (standard sales rights)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.user = new_test_user(env, login='std_regression_user', groups=','.join([
            'sales_team.group_sale_salesman_all_leads', 'stock.group_stock_manager', 'account.group_account_invoice']))
        cls.sup = new_test_user(env, login='std_regression_sup', groups='dist_van_sales.group_dist_supervisor')
        cls.partner = env['res.partner'].create({'name': 'Regression customer'})
        cls.product = env['product.product'].create({
            'name': 'Regression product', 'type': 'product', 'list_price': 100.0, 'invoice_policy': 'delivery'})
        cls.wh = env['stock.warehouse'].search([('company_id', '=', env.company.id)], limit=1)
        env['stock.quant']._update_available_quantity(cls.product, cls.wh.lot_stock_id, 50)

    def test_sale_delivery_invoice_payment(self):
        """Normal SO: confirm, validate delivery, invoice, register payment → paid."""
        env = self.env(user=self.user)
        so = env['sale.order'].create({
            'partner_id': self.partner.id,
            'order_line': [(0, 0, {'product_id': self.product.id, 'product_uom_qty': 3, 'price_unit': 100.0})],
        })
        so.action_confirm()
        self.assertEqual(so.state, 'sale')
        picking = so.picking_ids
        self.assertEqual(len(picking), 1)
        self.assertEqual(picking.picking_type_id, self.wh.out_type_id, 'standard delivery type, not Distribution Delivery')
        picking.move_ids.quantity = 3
        picking.move_ids.picked = True
        picking.button_validate()
        self.assertEqual(picking.state, 'done')
        self.assertEqual(so.order_line.qty_delivered, 3)
        invoice = so._create_invoices()
        invoice.action_post()
        self.assertEqual(invoice.payment_state, 'not_paid')
        wizard = env['account.payment.register'].with_context(
            active_model='account.move', active_ids=invoice.ids).create({})
        wizard.action_create_payments()
        self.assertIn(invoice.payment_state, ('paid', 'in_payment'))
        self.assertEqual(self.product.with_context(warehouse=self.wh.id).qty_available, 47)

    def test_receipt(self):
        """Normal receipt: validate an incoming transfer → stock increases."""
        env = self.env(user=self.user)
        supplier = self.env.ref('stock.stock_location_suppliers')
        picking = env['stock.picking'].create({
            'picking_type_id': self.wh.in_type_id.id, 'location_id': supplier.id,
            'location_dest_id': self.wh.lot_stock_id.id, 'partner_id': self.partner.id,
            'move_ids': [(0, 0, {'name': 'in', 'product_id': self.product.id, 'product_uom_qty': 5,
                                 'product_uom': self.product.uom_id.id, 'location_id': supplier.id,
                                 'location_dest_id': self.wh.lot_stock_id.id})],
        })
        picking.action_confirm()
        picking.move_ids.quantity = 5
        picking.move_ids.picked = True
        picking.button_validate()
        self.assertEqual(picking.state, 'done')
        self.assertEqual(self.product.with_context(warehouse=self.wh.id).qty_available, 55)

    def test_customer_payment(self):
        """Normal inbound customer payment posts."""
        env = self.env(user=self.user)
        journal = env['account.journal'].search([('type', 'in', ('bank', 'cash')), ('company_id', '=', env.company.id)], limit=1)
        payment = env['account.payment'].create({
            'payment_type': 'inbound', 'partner_type': 'customer', 'partner_id': self.partner.id,
            'amount': 25.0, 'journal_id': journal.id})
        payment.action_post()
        self.assertEqual(payment.state, 'posted')

    def test_supervisor_keeps_standard_sales(self):
        """DEC-052: a Supervisor (implies Sales: All Documents) still creates/confirms normal SOs and
        sees all normal SOs (RR-04e only narrows Day SOs, from Step 6)."""
        other = self.env['sale.order'].create({'partner_id': self.partner.id})
        env = self.env(user=self.sup)
        self.assertIn(other, env['sale.order'].search([]))
        so_form = Form(env['sale.order'])
        so_form.partner_id = self.partner
        with so_form.order_line.new() as line:
            line.product_id = self.product
            line.product_uom_qty = 1
        so = so_form.save()
        so.action_confirm()
        self.assertEqual(so.state, 'sale')
