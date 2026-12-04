from odoo import fields, models


class DistDeviceReleaseWizard(models.TransientModel):
    """FR-DEV-05 Release phone confirmation (DEC-113 P-04): shows the last reported unsent count and its report time;
    a positive count needs the explicit override."""
    _name = 'dist.device.release.wizard'
    _description = 'Release phone'

    device_id = fields.Many2one('dist.device', required=True, readonly=True)
    unsynced_count = fields.Integer(related='device_id.unsynced_count', string='Last reported unsent items')
    unsynced_reported_on = fields.Datetime(related='device_id.unsynced_reported_on', string='Reported on')
    override = fields.Boolean(string='Release although unsent items were reported')

    def action_confirm(self):
        """FR-DEV-05: release after the caller's ADM check (in ``_dist_release``)."""
        self.ensure_one()
        self.device_id._dist_release(override=self.override)
        return {'type': 'ir.actions.act_window_close'}
