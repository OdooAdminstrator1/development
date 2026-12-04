"""FR-SO-04 / DEC-115 D-13 (option 1): currency-compatible distribution prices.

A fixed price on a distribution pricelist (a company's SET-G-01 ``dist_pricelist_id``) may have at most the decimal
places of the pricelist currency; the server refuses more, from the form and from any other write. Prices that were
already incompatible are listed (``Distribution prices to fix``), never changed automatically. Rules that compute
the price (percentage, formula, other pricelist) are listed too: their result is not checked when they are saved.
FR-SO-04 stays the backstop: Create Day SO refuses a mismatch and creates nothing.
"""
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools import float_compare, float_round


def _dist_extra_decimals(value, currency):
    return float_compare(value, float_round(value, precision_rounding=currency.rounding), precision_digits=10) != 0


class ProductPricelistItem(models.Model):
    _inherit = 'product.pricelist.item'

    dist_price_issue = fields.Selection([('decimals', 'More decimals than the currency'),
                                         ('computed', 'Computed price (not checked)')],
                                        string='Distribution price issue', compute='_compute_dist_price_issue',
                                        search='_search_dist_price_issue')

    def _dist_is_distribution(self):
        pricelists = self.env['res.company'].search([]).mapped('dist_pricelist_id')  # the writer's companies (no elevation)
        return self.filtered(lambda item: item.pricelist_id in pricelists)

    def _dist_issue(self):
        self.ensure_one()
        if self.compute_price != 'fixed':
            return 'computed'
        currency = self.pricelist_id.currency_id or self.currency_id
        return 'decimals' if currency and _dist_extra_decimals(self.fixed_price, currency) else False

    @api.depends('compute_price', 'fixed_price', 'pricelist_id', 'pricelist_id.currency_id')
    def _compute_dist_price_issue(self):
        distribution = self._dist_is_distribution()
        for item in self:
            item.dist_price_issue = item._dist_issue() if item in distribution else False

    def _search_dist_price_issue(self, operator, value):
        if operator not in ('=', '!=', 'in', 'not in'):
            raise NotImplementedError(operator)
        pricelists = self.env['res.company'].search([]).mapped('dist_pricelist_id')  # the writer's companies (no elevation)
        items = self.search([('pricelist_id', 'in', pricelists.ids)])
        wanted = value if isinstance(value, (list, tuple)) else [value]
        matched = [i.id for i in items if i._dist_issue() in wanted]
        if operator in ('!=', 'not in'):
            matched = [i for i in items.ids if i not in matched]
            wanted = [] if False in wanted else [False]
        domain = [('id', 'in', matched)]
        if False in wanted:                      # items outside a distribution pricelist have no issue
            domain = ['|'] + domain + [('pricelist_id', 'not in', pricelists.ids)]
        return domain

    @api.constrains('compute_price', 'fixed_price', 'pricelist_id')
    def _check_dist_price_precision(self):
        """D-13: refused on the server for every writer (form, import, RPC)."""
        for item in self._dist_is_distribution():
            if item._dist_issue() == 'decimals':
                currency = item.pricelist_id.currency_id
                raise ValidationError(_('The distribution price %(price)s of %(item)s has more decimals than %(currency)s '
                                        'allows (%(digits)s).', price=item.fixed_price, item=item.display_name,
                                        currency=currency.name, digits=currency.decimal_places))

    @api.onchange('fixed_price')
    def _onchange_dist_price_precision(self):
        if self.compute_price == 'fixed' and self.pricelist_id and self in self._dist_is_distribution() \
                and self._dist_issue() == 'decimals':
            return {'warning': {'title': _('Distribution price'), 'message': _(
                'Distribution prices may have at most %s decimals.', self.pricelist_id.currency_id.decimal_places)}}

    @api.model
    def action_dist_prices_to_fix(self):
        """D-13: the existing distribution prices to fix and the computed rules whose result is not checked."""
        return {'type': 'ir.actions.act_window', 'name': _('Distribution prices to fix'), 'res_model': 'product.pricelist.item',
                'view_mode': 'tree,form', 'domain': [('dist_price_issue', '!=', False)],
                'views': [(self.env.ref('dist_van_sales.view_dist_price_issue_tree').id, 'tree'), (False, 'form')]}
