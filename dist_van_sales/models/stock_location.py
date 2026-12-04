from odoo import api, fields, models


class StockLocation(models.Model):
    """X-05: identifies vehicle locations (inverse of ``dist.vehicle.location_id``)."""
    _inherit = 'stock.location'

    dist_vehicle_ids = fields.One2many('dist.vehicle', 'location_id', context={'active_test': False})
    dist_vehicle_id = fields.Many2one('dist.vehicle', string='Distribution vehicle', compute='_compute_dist_vehicle_id',
                                      store=True, index=True)

    @api.depends('dist_vehicle_ids')
    def _compute_dist_vehicle_id(self):
        for loc in self:
            loc.dist_vehicle_id = loc.dist_vehicle_ids[:1]
