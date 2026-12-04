from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    """X-01 exposed in the standard Settings page for Settings administrators (FR-SET-01,
    DEC-101). ADM uses the dedicated screen ``dist.settings.wizard`` instead."""
    _inherit = 'res.config.settings'

    dist_pricelist_id = fields.Many2one(related='company_id.dist_pricelist_id', readonly=False)
    # FR-SO-04 / DEC-115 D-13: existing distribution prices to fix are listed, never changed automatically
    dist_price_issue_count = fields.Integer(compute='_compute_dist_price_issue_count', string='Distribution prices to fix')

    def _compute_dist_price_issue_count(self):
        count = self.env['product.pricelist.item'].search_count([('dist_price_issue', '=', 'decimals')])
        for settings in self:
            settings.dist_price_issue_count = count

    def action_dist_prices_to_fix(self):
        return self.env['product.pricelist.item'].action_dist_prices_to_fix()
    dist_customer_id = fields.Many2one(related='company_id.dist_customer_id', readonly=False)
    dist_retailer_creation_mode = fields.Selection(related='company_id.dist_retailer_creation_mode', readonly=False)
    dist_unsynced_warning_hours = fields.Integer(related='company_id.dist_unsynced_warning_hours', readonly=False)
    dist_max_open_days = fields.Integer(related='company_id.dist_max_open_days', readonly=False)
    dist_sales_tax_id = fields.Many2one(related='company_id.dist_sales_tax_id', readonly=False)
    dist_cash_journal_id = fields.Many2one(related='company_id.dist_cash_journal_id', readonly=False)
