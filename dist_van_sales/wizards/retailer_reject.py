"""W-05 ``dist.retailer.reject.wizard`` (FR-RET-06, SM-07-T04/T05, BR-25, DEC-077).

* Deactivate (SM-07-T05): SUP/ADM reject a ``to_approve`` retailer; it becomes ``rejected`` and archived. Its
  pre-invoices, collections and open balance are not touched and stay collectable.
* Merge (SM-07-T04, FR-RET-07 as amended by DEC-115, option A with A1): every pre-invoice of the rejected retailer,
  on open and closed Business Days, is re-linked to the target. Only ``retailer_id`` changes (amounts, accounting
  entries, states, the region snapshot and the Business Day stay). The caller must be able to write every affected
  pre-invoice; otherwise the whole merge is refused and the message gives only the count of records outside the
  caller's scope (SE-34, the only elevated read). A target in another region needs an explicit confirmation that
  the proposing distributor may lose mobile access to the moved debts. Audit: chatter on both retailers and on each
  moved pre-invoice.
  Concurrency: sales to a retailer To approve come only from the distributor who proposed it (RR-03), and each sale
  takes the versioned lock of that distributor's van; Merge takes the same lock (DEC-105 order: vehicle only), so a
  sale committed after Merge's snapshot makes Merge retry, and a sale after Merge sees the retailer rejected.
"""
from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.addons.dist_van_sales.models.dist_common import dist_state_label

ADM = 'dist_van_sales.group_dist_admin'
SUP = 'dist_van_sales.group_dist_supervisor'


class DistRetailerRejectWizard(models.TransientModel):
    _name = 'dist.retailer.reject.wizard'
    _description = 'Reject retailer'

    retailer_id = fields.Many2one('dist.retailer', required=True, readonly=True, ondelete='cascade')
    mode = fields.Selection([('deactivate', 'Deactivate'), ('merge', 'Merge into existing retailer')],
                            required=True, default='deactivate')
    target_id = fields.Many2one('dist.retailer', string='Merge into',
                                domain="[('id', '!=', retailer_id), ('approval_state', '=', 'approved')]")
    note = fields.Text()
    cross_region = fields.Boolean(compute='_compute_cross_region')
    confirm_cross_region = fields.Boolean(string='I understand that the proposing distributor may lose mobile access to '
                                                 'the moved debts')

    @api.depends('mode', 'target_id', 'retailer_id')
    def _compute_cross_region(self):
        for wizard in self:
            wizard.cross_region = bool(wizard.mode == 'merge' and wizard.target_id
                                       and wizard.target_id.region_id != wizard.retailer_id.region_id)

    def _dist_check_caller(self):
        user = self.env.user
        if not (user.has_group(SUP) or user.has_group(ADM)):
            raise AccessError(_('Only a Supervisor or a Distribution Admin can reject retailers.'))

    @api.model_create_multi
    def create(self, vals_list):
        self._dist_check_caller()
        return super().create(vals_list)

    def action_confirm(self):
        self.ensure_one()
        self._dist_check_caller()
        retailer = self.retailer_id
        retailer.check_access_rights('write')
        retailer.check_access_rule('write')
        if retailer.approval_state != 'to_approve':
            raise UserError(_('Only a retailer waiting for approval can be rejected (%(retailer)s is %(state)s).',
                              retailer=retailer.display_name, state=dist_state_label(retailer, 'approval_state')))
        if self.mode == 'merge':
            return self._dist_merge()
        retailer._dist_system().write({'approval_state': 'rejected', 'active': False})
        retailer.message_post(body=_('Retailer rejected and deactivated.%s', (' ' + self.note) if self.note else ''))
        return {'type': 'ir.actions.act_window_close'}

    def _dist_merge(self):
        """FR-RET-07 / SM-07-T04 / BR-25 (DEC-115). Called after the caller and retailer checks."""
        retailer, target = self.retailer_id, self.target_id
        if not target:
            raise UserError(_('Choose the retailer to merge into.'))
        target.check_access_rule('read')
        if target == retailer or target.approval_state != 'approved' or not target.active                 or target.company_id != retailer.company_id:
            raise UserError(_('The target must be another approved, active retailer of the same company.'))
        if target.region_id != retailer.region_id and not self.confirm_cross_region:
            raise UserError(_('%(target)s is in region %(region)s: the distributor who proposed %(retailer)s may lose mobile '
                              'access to the moved debts. Confirm this to merge.', target=target.display_name,
                              region=target.region_id.display_name, retailer=retailer.display_name))
        Invoice = self.env['dist.pre.invoice'].with_context(active_test=False)
        Invoice.check_access_rights('write')
        total, van_id = self._dist_se34_scope(retailer)
        self.env['dist.vehicle'].browse(van_id)._dist_lock_van()           # serializes with that distributor's sales
        invoices = Invoice.search([('retailer_id', '=', retailer.id)])
        writable = invoices._filter_access_rules('write') if invoices else invoices
        if len(writable) != total:
            raise UserError(_('%s pre-invoice(s) of this retailer are outside your access; nothing was merged. '
                              'Ask a Distribution Admin.', total - len(writable)))
        moved = invoices.sorted('id')
        if moved:
            moved._dist_system().write({'retailer_id': target.id})
            for invoice in moved:
                invoice.message_post(body=_('Retailer changed from %(old)s to %(new)s by the merge of %(old)s (FR-RET-07).',
                                            old=retailer.display_name, new=target.display_name))
        retailer._dist_system().write({'approval_state': 'rejected', 'active': False, 'merged_into_id': target.id})
        summary = _('%(count)s pre-invoice(s): %(names)s.', count=len(moved), names=', '.join(moved.mapped('name')) or _('none'))
        retailer.message_post(body=_('Retailer rejected and merged into %(target)s. %(summary)s%(note)s', target=target.display_name,
                                     summary=summary, note=(' ' + self.note) if self.note else ''))
        target.message_post(body=_('Retailer %(retailer)s merged into this retailer. %(summary)s', retailer=retailer.display_name,
                                   summary=summary))
        return {'type': 'ir.actions.act_window_close'}

    @api.model
    def _dist_se34_scope(self, retailer):
        """SE-34 ``retailer.merge_scope_count``: the number of the retailer's pre-invoices (never the records) and the
        id of the proposing distributor's current van, used only for the DEC-105 lock."""
        system = self.env['dist.pre.invoice'].sudo().with_context(active_test=False)  # SE-34 retailer.merge_scope_count
        total = system.search_count([('retailer_id', '=', retailer.id)])
        van_id = system.env['dist.retailer'].browse(retailer.id).created_by_distributor_id.vehicle_id.id
        return total, van_id
