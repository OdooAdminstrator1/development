from odoo import fields, models


class DistScrapReason(models.Model):
    """DEC-106 / FR-STK-07: module-managed distribution scrap reason catalog (Odoo 17.0 has no
    standard scrap reason tags). Used on van scraps; reported in RPT-06 (Step 8)."""
    _name = 'dist.scrap.reason'
    _inherit = 'dist.reason.mixin'
    _description = 'Distribution Scrap Reason'

    _sql_constraints = [('code_company_uniq', 'unique(company_key, code)', 'The reason code must be unique per company.')]
