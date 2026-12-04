from odoo import fields, models


class DistStartClosingWizard(models.TransientModel):
    """FR-DDY-05 Start closing confirmation: the app's last sync time and last reported unsynced count (DEC-068)."""
    _name = 'dist.start.closing.wizard'
    _description = 'Start closing confirmation'

    day_id = fields.Many2one('dist.distributor.day', required=True, readonly=True)
    last_sync_on = fields.Datetime(related='day_id.distributor_id.last_sync_on', string='Last sync of the app')
    unsynced_count = fields.Integer(related='day_id.distributor_id.unsynced_count', string='Unsent items last reported')
    unsynced_reported_on = fields.Datetime(related='day_id.distributor_id.unsynced_reported_on', string='Reported on')

    def action_confirm(self):
        """FR-DDY-05: start closing after the confirmation (the action checks the caller's rights itself)."""
        self.ensure_one()
        self.day_id.with_context(dist_ask_start_closing=False).action_start_closing()
        return {'type': 'ir.actions.act_window_close'}
