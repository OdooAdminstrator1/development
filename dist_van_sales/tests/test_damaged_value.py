"""RPT-06 / TS-11 value (DEC-115 D-18, option A): the scrap move's recorded valuation layers in company currency, under the
standard, average and FIFO costing methods; a later cost change does not move it, a later FIFO correction linked to
the scrap move does; a scrap without a layer shows "value unavailable"."""
from odoo.tests import tagged

from .test_step5 import Step5Common


@tagged('post_install', '-at_install')
class TestDamagedValue(Step5Common):

    def setUp(self):
        super().setUp()
        self.categ = self.env['product.category'].create({'name': 'D-18 valuation'})
        self.prod_a.categ_id = self.categ
        self.day.with_user(self.whk).action_start_closing()

    def _method(self, method, cost):
        self.categ.property_cost_method = method
        self.prod_a.standard_price = cost

    def _scrap(self, qty):
        action = self.day.with_user(self.whk).action_report_damaged()
        scrap = self.env['stock.scrap'].with_user(self.whk).with_context(**action['context']).create(
            {'product_id': self.prod_a.id, 'scrap_qty': qty, 'dist_scrap_reason_ids': [(6, 0, self.reason.ids)]})
        scrap.with_user(self.sup).action_validate()
        return scrap

    def _row(self, scrap):
        self.env.flush_all()
        self.env.invalidate_all()
        return self.env['dist.report.damaged'].with_user(self.sup).search([('scrap_id', '=', scrap.id)])

    def test_standard_cost_fixed_at_scrap_time(self):
        """Standard price: value = qty × the cost on the scrap date, in company currency; a later cost change of the
        product (a revaluation layer without a move) leaves the reported value unchanged."""
        self._method('standard', 7.0)
        scrap = self._scrap(3)
        row = self._row(scrap)
        self.assertEqual((row.value_state, row.value, row.currency_id), ('recorded', 21.0, self.c1.currency_id))
        self.prod_a.standard_price = 9.0
        self.assertEqual(self._row(scrap).value, 21.0)

    def test_average_cost(self):
        """AVCO: value = qty × the average cost at the moment of the scrap."""
        self._method('average', 5.0)
        self.assertEqual(self._row(self._scrap(2)).value, 10.0)

    def test_fifo_later_correction_counts(self):
        """FIFO: the van stock of the fixture has no valuation layers, so the scrap leaves negative valued stock at
        the current cost (2 × 4); the next receipt at 6 adds a correction layer linked to the scrap move, and the
        reported value becomes the actual cost (2 × 6)."""
        self._method('fifo', 4.0)
        scrap = self._scrap(2)
        self.assertEqual(self._row(scrap).value, 8.0)
        receipt = self.env['stock.picking'].create({
            'picking_type_id': self.wh1.in_type_id.id, 'location_id': self.env.ref('stock.stock_location_suppliers').id,
            'location_dest_id': self.wh1.lot_stock_id.id,
            'move_ids': [(0, 0, {'name': 'in', 'product_id': self.prod_a.id, 'product_uom_qty': 5, 'price_unit': 6.0,
                                 'product_uom': self.prod_a.uom_id.id,
                                 'location_id': self.env.ref('stock.stock_location_suppliers').id,
                                 'location_dest_id': self.wh1.lot_stock_id.id})]})
        receipt.action_confirm()
        receipt.move_ids.quantity = 5
        receipt.move_ids.picked = True
        receipt.button_validate()
        self.assertEqual(self._row(scrap).value, 12.0)

    def test_no_layer_value_unavailable(self):
        """A scrap without any valuation layer (e.g. recorded before valuation existed) shows "value unavailable",
        never 0 or the current cost (FIXTURE-ONLY: its layers are removed)."""
        self._method('standard', 7.0)
        scrap = self._scrap(1)
        self.env.flush_all()
        self.env.cr.execute('DELETE FROM stock_valuation_layer WHERE stock_move_id IN (SELECT id FROM stock_move WHERE scrap_id = %s)',
                            [scrap.id])
        row = self._row(scrap)
        self.assertEqual((row.value_state, row.value), ('unavailable', 0.0))
        self.env.cr.execute('SELECT value FROM dist_report_damaged WHERE scrap_id = %s', [scrap.id])
        self.assertIsNone(self.env.cr.fetchone()[0])                        # empty, not a substituted 0
