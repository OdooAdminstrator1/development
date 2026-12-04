from odoo import fields, models


class DistDeviceBlockWizard(models.TransientModel):
    """Reason entry for SM-09-T04 "Block device" (FR-DEV-03)."""
    _name = 'dist.device.block.wizard'
    _description = 'Block Device'

    device_ids = fields.Many2many('dist.device', required=True)
    reason = fields.Char(required=True)

    def action_block(self):
        self.ensure_one()
        self.device_ids._dist_block(self.reason)
        return {'type': 'ir.actions.act_window_close'}
