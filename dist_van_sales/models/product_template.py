from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class ProductTemplate(models.Model):
    """X-04 / BR-49: "Sold by distributors" only for storable products."""
    _inherit = 'product.template'

    dist_sold_by_distributors = fields.Boolean(string='Sold by distributors', default=False, tracking=True)

    @api.constrains('dist_sold_by_distributors', 'detailed_type')
    def _check_dist_sold_by_distributors(self):
        for tmpl in self:
            if tmpl.dist_sold_by_distributors and tmpl.type != 'product':
                raise ValidationError(_('Only storable products can be sold by distributors (%s).', tmpl.display_name))   # ASM-02
