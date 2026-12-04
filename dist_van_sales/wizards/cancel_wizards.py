from odoo import _, fields, models
from odoo.exceptions import AccessError

ADM = 'dist_van_sales.group_dist_admin'
SUP = 'dist_van_sales.group_dist_supervisor'


def _check(env, message):
    if not (env.user.has_group(SUP) or env.user.has_group(ADM)):
        raise AccessError(message)


class DistPreInvoiceCancelWizard(models.TransientModel):
    """W-04 (FR-SAL-06/07, SM-03-T05/T06): SUP/ADM cancel with an active reason."""
    _name = 'dist.pre.invoice.cancel.wizard'
    _description = 'Cancel pre-invoice'

    pre_invoice_id = fields.Many2one('dist.pre.invoice', required=True, readonly=True)
    reason_id = fields.Many2one('dist.cancel.reason', required=True, domain="[('active', '=', True)]")
    note = fields.Text()

    def action_confirm(self):
        self.ensure_one()
        _check(self.env, _('Only a Supervisor or a Distribution Admin can cancel a pre-invoice.'))
        self.pre_invoice_id.check_access_rule('write')
        self.pre_invoice_id._dist_cancel(self.reason_id, self.note, 'supervisor')
        return {'type': 'ir.actions.act_window_close'}


class DistCollectionCancelWizard(models.TransientModel):
    """W-08 (FR-COL-06, SM-05-T04): SUP/ADM cancel a synced collection with a reason."""
    _name = 'dist.collection.cancel.wizard'
    _description = 'Cancel collection'

    collection_id = fields.Many2one('dist.collection', required=True, readonly=True)
    reason_id = fields.Many2one('dist.cancel.reason', required=True, domain="[('active', '=', True)]")
    note = fields.Text()

    def action_confirm(self):
        self.ensure_one()
        _check(self.env, _('Only a Supervisor or a Distribution Admin can cancel a collection.'))
        self.collection_id.check_access_rule('write')
        self.collection_id._dist_cancel(self.reason_id, self.note)
        return {'type': 'ir.actions.act_window_close'}
