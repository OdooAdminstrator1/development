from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from ..models.res_company import DIST_SETTING_FIELDS

G_ADMIN = 'dist_van_sales.group_dist_admin'


class DistSettingsWizard(models.TransientModel):
    """FR-SET-01 (DEC-101 D1): Distribution › Configuration › Settings screen for ADM.

    Saving writes exactly SET-G-01 … SET-G-07 of the user's current company through system
    effect SE-01 ``settings.write_company_fields`` (Part 08 §8.7). ADM needs neither Settings
    administrator nor Access-Rights administrator rights. Settings administrators keep the
    standard Settings page (``res.config.settings``) for the same fields.
    """
    _name = 'dist.settings.wizard'
    _description = 'Distribution Settings'

    company_id = fields.Many2one('res.company', string='Company', required=True, readonly=True,
                                 default=lambda self: self.env.company)
    dist_pricelist_id = fields.Many2one('product.pricelist', string='Distribution pricelist')
    dist_customer_id = fields.Many2one('res.partner', string='Distribution Customer')
    dist_retailer_creation_mode = fields.Selection(
        [('office_only', 'Office only'), ('office_and_app', 'Office + app proposal')],
        string='Retailer creation mode', required=True, default='office_only')
    dist_unsynced_warning_hours = fields.Integer(string='Unsynced warning after (hours)')
    dist_max_open_days = fields.Integer(string='Maximum Business Day open duration (calendar days)')
    dist_sales_tax_id = fields.Many2one('account.tax', string='Distribution sales tax (price included)')
    dist_cash_journal_id = fields.Many2one('account.journal', string='Default distribution cash journal')
    currency_id = fields.Many2one(related='dist_pricelist_id.currency_id', string='Distribution currency')

    @api.model
    def _dist_check_caller(self):
        if not self.env.user.has_group(G_ADMIN):
            raise AccessError(_('Only a Distribution Admin can change the distribution settings.'))

    @api.model
    def default_get(self, fields_list):
        self._dist_check_caller()
        res = super().default_get(fields_list)
        company = self.env.company
        res['company_id'] = company.id
        for name in DIST_SETTING_FIELDS:
            if name in fields_list:
                value = company[name]
                res[name] = value.id if isinstance(value, models.BaseModel) else value
        return res

    def action_save(self):
        """SE-01 ``settings.write_company_fields``.

        Checked as the caller before elevation: ADM group; the screen's company is the caller's
        current company (``env.company`` is validated by Odoo against the user's allowed
        companies); every referenced record is readable by the caller. The written values are
        built here from the seven SET-G fields only; Part 07 validations run as constraints of
        ``res.company`` during the write.
        """
        self.ensure_one()
        self._dist_check_caller()
        company = self.env.company
        if self.company_id != company or company not in self.env.user.company_ids:
            raise AccessError(_('The distribution settings can only be saved for your current company.'))
        vals = {}
        for name in DIST_SETTING_FIELDS:
            value = self[name]
            if isinstance(value, models.BaseModel):
                if value:
                    value.check_access_rights('read')
                    value.check_access_rule('read')
                vals[name] = value.id
            else:
                vals[name] = value
        if not vals['dist_retailer_creation_mode']:
            raise UserError(_('Choose a retailer creation mode.'))
        company.sudo().write(vals)  # SE-01 settings.write_company_fields (DEC-101 D1, FR-SET-01)
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'type': 'success', 'message': _('Distribution settings saved for %s.', company.name),
                       'next': {'type': 'ir.actions.act_window_close'}},
        }
