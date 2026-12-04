from odoo import _, api, fields, models
from odoo.exceptions import UserError


class DistReasonMixin(models.AbstractModel):
    """M-09 / M-10 common fields (FR-RSN-01). ``company_key`` makes the code unique per model and
    company including global (no company) records (ISSUE-32)."""
    _name = 'dist.reason.mixin'
    _description = 'Distribution reason (common)'
    _order = 'name'

    name = fields.Char(required=True, translate=True)
    code = fields.Char(required=True)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', index=True, default=lambda self: self.env.company)
    company_key = fields.Integer(compute='_compute_company_key', store=True)

    @api.depends('company_id')
    def _compute_company_key(self):
        for rec in self:
            rec.company_key = rec.company_id.id or 0


class DistCashReason(models.Model):
    """M-09 cash-difference reasons; FR-RSN-02 / FLD-03 system reason "Retailer credit"."""
    _name = 'dist.cash.reason'
    _inherit = 'dist.reason.mixin'
    _description = 'Cash Difference Reason'

    is_system = fields.Boolean(string='System reason', readonly=True, default=False)

    _sql_constraints = [('code_company_uniq', 'unique(company_key, code)', 'The reason code must be unique per company.')]

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su and any(vals.get('is_system') for vals in vals_list):
            raise UserError(_('System reasons are created by the module only.'))
        return super().create(vals_list)

    def write(self, vals):
        """FLD-03: the system reason cannot be archived or renamed (any language); is_system is not
        settable by users."""
        if not self.env.su:
            if 'is_system' in vals:
                raise UserError(_('System reasons are created by the module only.'))
            system = self.filtered('is_system')
            if system and ({'name', 'code', 'company_id'} & set(vals) or ('active' in vals and not vals['active'])):
                raise UserError(_('The system reason "%s" cannot be renamed, archived or moved.', system[0].name))
        return super().write(vals)

    def update_field_translations(self, field_name, translations):
        """FLD-03: renaming through the translation dialog is refused too."""
        if not self.env.su and field_name == 'name' and self.filtered('is_system'):
            raise UserError(_('The system reason "%s" cannot be renamed, archived or moved.', self.filtered('is_system')[0].name))
        return super().update_field_translations(field_name, translations)

    def unlink(self):
        if self.filtered('is_system'):
            raise UserError(_('The system reason "%s" cannot be deleted.', self.filtered('is_system')[0].name))
        return super().unlink()


class DistCancelReason(models.Model):
    """M-10 pre-invoice cancellation reasons (FR-RSN-01)."""
    _name = 'dist.cancel.reason'
    _inherit = 'dist.reason.mixin'
    _description = 'Cancellation Reason'

    _sql_constraints = [('code_company_uniq', 'unique(company_key, code)', 'The reason code must be unique per company.')]
