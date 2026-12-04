from odoo import _, api, fields, models
from odoo.exceptions import UserError


class DistRegion(models.Model):
    """M-01 Region (FR-REG-01, FR-REG-02, DEC-072)."""
    _name = 'dist.region'
    _description = 'Distribution Region'
    _order = 'name'

    name = fields.Char(required=True, translate=True)
    code = fields.Char(required=True)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company, index=True)
    retailer_count = fields.Integer(string='Retailers', compute='_compute_retailer_count')
    distributor_ids = fields.One2many('dist.distributor', 'region_id', string='Distributors')

    _sql_constraints = [
        ('code_company_uniq', 'unique(company_id, code)', 'The region code must be unique per company.'),  # L-CST-M-01
    ]

    def _compute_retailer_count(self):
        """M-01: count of active approved retailers."""
        data = dict(self.env['dist.retailer']._read_group(
            [('region_id', 'in', self.ids), ('approval_state', '=', 'approved')], ['region_id'], ['__count']))
        for region in self:
            region.retailer_count = data.get(region, 0)

    def write(self, vals):
        if 'active' in vals and not vals['active']:
            self._dist_check_archivable()
        return super().write(vals)

    def _dist_check_archivable(self):
        """FR-REG-02: no archive while an active distributor or active retailer is assigned."""
        for region in self.filtered('active'):
            distributors = self.env['dist.distributor'].search([('region_id', '=', region.id)])
            retailers = self.env['dist.retailer'].search([('region_id', '=', region.id)])
            if distributors or retailers:
                names = (distributors.mapped('display_name') + retailers.mapped('display_name'))
                shown = ', '.join(names[:5]) + (_(' and %s more', len(names) - 5) if len(names) > 5 else '')
                raise UserError(_('The region %(region)s cannot be archived: it is assigned to %(names)s.',
                                  region=region.display_name, names=shown))
