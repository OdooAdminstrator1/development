"""FR-SO-04 / DEC-115 D-13 (option 1): currency-compatible distribution prices on the server, the list of existing
incompatible prices, and a study of the mismatches that can still reach the FR-SO-04 backstop (fractional
quantities, tax rounding, prices with more decimals sent by the app). Each study test states what happens; the
results are reported in ``IMPLEMENTATION/evidence/dec115/README.md``."""
import logging

from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from odoo.addons.dist_van_sales.models.dist_pre_invoice import DistSyncError

from .test_step6 import Step6Common

_logger = logging.getLogger(__name__)


@tagged('post_install', '-at_install')
class TestDistributionPricePrecision(Step6Common):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref('product.decimal_price').digits = 4          # prices may carry more decimals than the currency
        cls.currency = cls.pl1.currency_id
        cls.currency.rounding = 0.01                             # FIXTURE-ONLY: a 2-decimal distribution currency

    def _item(self, pricelist, price, **vals):
        return self.env['product.pricelist.item'].create(dict({
            'pricelist_id': pricelist.id, 'applied_on': '0_product_variant', 'product_id': self.prod_b.id,
            'compute_price': 'fixed', 'fixed_price': price}, **vals))

    def test_fixed_price_precision_and_list(self):
        """D-13: a fixed price with more decimals than the currency is refused on the distribution pricelist (create
        and write); other pricelists keep the standard behaviour; existing incompatible prices and computed rules are
        listed and not changed."""
        with self.assertRaisesRegex(ValidationError, 'more decimals than'):
            self._item(self.pl1, 1.255)
        item = self._item(self.pl1, 1.25)
        with self.assertRaisesRegex(ValidationError, 'more decimals than'), self.env.cr.savepoint():
            item.write({'fixed_price': 1.2501})
        item.invalidate_recordset()
        other = self.env['product.pricelist'].create({'name': 'Retail', 'currency_id': self.currency.id})
        self._item(other, 1.255)                                                     # not a distribution pricelist
        self.env.cr.execute('UPDATE product_pricelist_item SET fixed_price = 1.255 WHERE id = %s', [item.id])  # FIXTURE-ONLY: old data
        self.env.invalidate_all()
        computed = self._item(self.pl1, 0, compute_price='percentage', percent_price=7.5, product_id=self.prod_a.id)
        action = self.env['product.pricelist.item'].action_dist_prices_to_fix()
        listed = self.env['product.pricelist.item'].search(action['domain'])
        mine = item | computed | self.env['product.pricelist.item'].search([('pricelist_id', '=', other.id)])
        self.assertEqual({(i, i.dist_price_issue) for i in listed & mine}, {(item, 'decimals'), (computed, 'computed')})
        self.assertEqual(item.fixed_price, 1.255)                                     # reported, not changed
        settings = self.env['res.config.settings'].create({})
        self.assertEqual(settings.dist_price_issue_count, len(listed.filtered(lambda i: i.dist_price_issue == 'decimals')))

    # ------------------------------------------------------------------ mismatch study (FR-SO-04 backstop)
    def _post(self, *sales):
        """The sales are on today's day; clear it and press Create Day SO."""
        self._clear()
        return self._create_day_so()

    def test_integer_quantities_match(self):
        """Integer quantities at a 2-decimal price: Σ of rounded line amounts = the SO total; no mismatch."""
        self._sale(1, price=1.25)
        self._sale(2, price=1.25)
        self._post()
        order = self.day.sale_order_id
        self.assertEqual(order.amount_total, 3.75)

    def test_tax_rounding_globally_matches(self):
        """With a price-included tax (SET-G-06) the tax rounding method does not change the total of integer
        quantities: no mismatch with 'round globally' either."""
        self.c1.tax_calculation_rounding_method = 'round_globally'
        self._sale(1, price=1.25)
        self._sale(3, price=1.25)
        self._post()
        self.assertEqual(self.day.sale_order_id.amount_total, 5.00)

    def test_fractional_quantities_remaining_mismatch(self):
        """REMAINING CASE: fractional quantities at a currency-compatible price. Each pre-invoice line rounds its own
        amount (0.5 × 1.25 = 0.625 → 0.63, twice = 1.26) while the aggregated SO line gives 1.0 × 1.25 = 1.25. The
        FR-SO-04 backstop refuses and creates nothing."""
        a, b = self._sale(0.5, price=1.25), self._sale(0.5, price=1.25)
        self.assertEqual((a.amount_total, b.amount_total), (0.63, 0.63))
        self._clear()
        with self.assertRaisesRegex(UserError, 'totals 1.25 but its pre-invoices total 1.26; nothing was created'),                 self.env.cr.savepoint():                                    # the request is rolled back
            self._create_day_so()
        self.assertFalse(self.env['sale.order'].search([('dist_business_day_id', '=', self.bd.id), ('dist_is_day_so', '=', True)]))
        self.assertEqual(self.day.state, 'cleared')
        _logger.info('D-13 study: fractional quantities 2 x 0.5 at 1.25 -> pre-invoices 1.26, Day SO 1.25: FR-SO-04 refuses')

    def test_app_price_with_more_decimals(self):
        """DEC-117 P-115-02 (INT-API-12): a price with more decimals than the currency is refused as INVALID_LINE on
        that line's price_unit_base; nothing is stored or rounded. A currency-valid price is accepted."""
        before = self.env['dist.pre.invoice'].search_count([])
        with self.assertRaises(DistSyncError) as caught:
            self._sale(2, price=1.255)
        self.assertEqual((caught.exception.code, caught.exception.field), ('INVALID_LINE', 'lines[0].price_unit_base'))
        self.assertIn('more decimals than the currency', caught.exception.args[0])
        self.assertEqual(self.env['dist.pre.invoice'].search_count([]), before)
        invoice = self._sale(2, price=1.25)
        self.assertEqual((invoice.line_ids.price_unit_base, invoice.amount_total), (1.25, 2.5))

    def test_payment_bound_is_the_stored_total(self):
        """DEC-117 rule 4: for currency-valid prices, the payment bound (Σ rounded line amounts) is the stored total:
        paying the stored total is accepted and leaves nothing due, one cent more is refused."""
        self.env['stock.quant']._update_available_quantity(self.prod_a, self.day.vehicle_id.location_id, 60)
        for qty, price in ((1, 0.01), (3, 1.25), (2, 0.33), (7, 1.99)):
            invoice = self._sale(qty, price=price, paid=0.0)
            self.assertEqual(invoice.amount_total, self.currency.round(qty * price))
            with self.assertRaisesRegex(DistSyncError, 'INVALID_PAYMENT'), self.env.cr.savepoint():
                self._sale(qty, price=price, paid=invoice.amount_total + 0.01)
            paid = self._sale(qty, price=price, paid=invoice.amount_total)
            self.assertTrue(self.currency.is_zero(paid.amount_due), (qty, price, paid.amount_due))

    # ------------------------------------------------------------------ P-115-02 trace (current behaviour, PROPOSED rule)
    def _half_cent_rule(self):
        """A computed distribution rule that gives 1.255 per unit (list price 2.51, 50 % off); D-13 lists it as
        'computed' and does not refuse it."""
        self.prod_a.list_price = 2.51
        self._item(self.pl1, 0, compute_price='percentage', percent_price=50, product_id=self.prod_a.id)
        server = self.pl1._get_product_price(self.prod_a, 1.0)
        self.assertAlmostEqual(server, 1.255, places=6)
        return server

    def test_p115_02_catalog_price_sale(self):
        """P-115-02, the official app (catalog price): the catalog sends the server price rounded to the currency
        (1.26); the app sells 3 × 1.26 = 3.78 and the server stores the same amounts. No price mismatch is flagged:
        ``currency.compare_amounts`` rounds both prices to the currency before comparing (1.255 → 1.26)."""
        self._half_cent_rule()
        catalog = self.env['dist.api']._api_catalog_rows(self.c1, self.prod_a)[0]['price']
        self.assertEqual(catalog, 1.26)
        invoice = self._sale(3, price=catalog, paid=3.78)
        line = invoice.line_ids
        self.assertEqual(tuple(round(x, 2) for x in (line.price_unit_base, line.price_subtotal, invoice.amount_total, invoice.amount_due)),
                         (1.26, 3.78, 3.78, 0.0))
        _logger.info('P-115-02 study: catalog 1.26, 3 units stored 3.78, price_mismatch=%s', invoice.price_mismatch)
        self.assertFalse(invoice.price_mismatch)

    def test_p115_02_client_price_with_more_decimals(self):
        """P-115-02 decided (DEC-117): a client that sends the unrounded 1.255 is refused with INVALID_LINE whatever it
        paid; nothing is stored, so no hidden 0.01 debt can arise. The catalog price 1.26 of the same rule is accepted
        without a mismatch."""
        self._half_cent_rule()
        for paid in (3.77, 3.78, 0.0):
            with self.assertRaisesRegex(DistSyncError, 'INVALID_LINE'), self.env.cr.savepoint():
                self._sale(3, price=1.255, paid=paid)
        invoice = self._sale(3, price=1.26, paid=3.78)
        self.assertEqual((round(invoice.amount_total, 2), round(invoice.amount_due, 2), invoice.price_mismatch), (3.78, 0.0, False))
        _logger.info('P-115-02 decided: client 1.255 refused INVALID_LINE; catalog 1.26 x 3 stored 3.78')
