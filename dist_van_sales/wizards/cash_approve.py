from odoo import _, fields, models
from odoo.exceptions import AccessError

ADM = 'dist_van_sales.group_dist_admin'
SUP = 'dist_van_sales.group_dist_supervisor'


class DistCashApproveWizard(models.TransientModel):
    """W-03 (SM-02-A3, FR-CSH-06/07, L-ACT-12): SUP/ADM approve the current unexplained difference with
    a non-system reason. The approved amount and the approver are taken on the server at confirmation."""
    _name = 'dist.cash.approve.wizard'
    _description = 'Approve cash difference'

    distributor_day_id = fields.Many2one('dist.distributor.day', required=True, readonly=True)
    amount_unexplained = fields.Monetary(related='distributor_day_id.amount_unexplained')
    currency_id = fields.Many2one(related='distributor_day_id.currency_id')
    reason_id = fields.Many2one('dist.cash.reason', required=True,
                                domain="[('active', '=', True), ('is_system', '=', False)]")
    note = fields.Text()

    def action_confirm(self):
        self.ensure_one()
        if not (self.env.user.has_group(SUP) or self.env.user.has_group(ADM)):
            raise AccessError(_('Only a Supervisor or a Distribution Admin can approve a cash difference.'))
        if self.create_uid != self.env.user:      # transient records are not owner-restricted in Odoo 17
            raise AccessError(_('Only the user who opened this confirmation can use it.'))
        self.distributor_day_id._dist_approve_cash(self.reason_id, self.note)
        return {'type': 'ir.actions.act_window_close'}
