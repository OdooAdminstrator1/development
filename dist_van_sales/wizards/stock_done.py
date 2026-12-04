from odoo import _, fields, models
from odoo.exceptions import AccessError

ADM = 'dist_van_sales.group_dist_admin'
WHK = 'dist_van_sales.group_dist_keeper'


class DistStockDoneWizard(models.TransientModel):
    """SM-02-A1 G4 / Q-S3-15: explicit confirmation of Stock done when draft scraps or unfinished
    transfers exist on the vehicle location. The warning is re-evaluated on the server at confirm."""
    _name = 'dist.stock.done.wizard'
    _description = 'Confirm Stock done'

    distributor_day_id = fields.Many2one('dist.distributor.day', required=True, readonly=True)
    warning = fields.Text(readonly=True)

    def action_confirm(self):
        self.ensure_one()
        user = self.env.user
        if not (user.has_group(WHK) or user.has_group(ADM)):
            raise AccessError(_('Only a Warehouse Keeper or a Distribution Admin can set Stock done.'))
        day = self.distributor_day_id
        day.check_access_rule('write')
        day._dist_apply_stock_done(confirmed=True)
        return {'type': 'ir.actions.act_window_close'}
