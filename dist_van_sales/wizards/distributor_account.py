import re

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.addons.dist_van_sales.models.dist_common import dist_state_label


def _check_password_policy(password):
    """BR-31 (Q-10): at least 8 characters with an uppercase letter, a lowercase letter and a digit."""
    if not password or len(password) < 8 or not re.search(r'[A-Z]', password) \
            or not re.search(r'[a-z]', password) or not re.search(r'\d', password):
        raise UserError(_('The password must have at least 8 characters, including an uppercase letter, '
                          'a lowercase letter and a digit.'))


class DistDistributorAccountWizard(models.TransientModel):
    """W-07 distributor account (FR-DST-01, FR-DST-04, SM-08-T01/T04, F-S1-02).

    Runs with the caller's own rights: Distribution Admin plus the standard Access Rights group
    are required (no elevation for the user record). The initial region history entry is written
    through SE-05 in the same transaction. The password is cleared from the wizard right after use
    (standard change-password wizard pattern) and is never logged or posted.
    """
    _name = 'dist.distributor.account.wizard'
    _description = 'Distributor Account'

    mode = fields.Selection([('create', 'Create'), ('reactivate', 'Reactivate')], default='create', required=True)
    distributor_id = fields.Many2one('dist.distributor', readonly=True)
    name = fields.Char()
    login = fields.Char()
    password = fields.Char(string='Initial password')
    phone = fields.Char()
    region_id = fields.Many2one('dist.region', domain="[('company_id', '=', company_id)]")
    company_id = fields.Many2one('res.company', required=True, readonly=True, default=lambda self: self.env.company)

    @api.model
    def default_get(self, fields_list):
        self.env['dist.distributor']._dist_check_account_authority()
        return super().default_get(fields_list)

    @api.model_create_multi
    def create(self, vals_list):
        self.env['dist.distributor']._dist_check_account_authority()
        return super().create(vals_list)

    def _dist_clear_password(self):
        self.write({'password': False})

    def action_create_account(self):
        """SM-08-T01: portal user (base.group_portal + Distributor only) and distributor in state new,
        plus the first region history entry (SE-05), all in one transaction."""
        self.ensure_one()
        Distributor = self.env['dist.distributor']
        Distributor._dist_check_account_authority()
        if self.mode != 'create':
            raise UserError(_('Use the reactivate mode for an existing distributor.'))
        if not (self.name and self.login and self.region_id):
            raise UserError(_('Name, login and region are required.'))
        company = self.env.company
        if self.company_id != company or self.region_id.company_id != company:
            raise UserError(_('The distributor and its region must belong to your current company.'))
        self.region_id.check_access_rule('read')
        _check_password_policy(self.password)
        login = self.login.strip()
        if self.env['res.users'].with_context(active_test=False).search_count([('login', '=', login)]):
            raise UserError(_('The login "%s" is already used.', login))
        password = self.password
        self._dist_clear_password()
        user = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': self.name, 'login': login, 'password': password,
            'groups_id': [(6, 0, [self.env.ref('base.group_portal').id,
                                  self.env.ref('dist_van_sales.group_dist_distributor').id])],
            'company_id': company.id, 'company_ids': [(6, 0, company.ids)],
        })
        distributor = Distributor._dist_system().create({
            'user_id': user.id, 'region_id': self.region_id.id, 'phone': self.phone, 'company_id': company.id})
        distributor._dist_lock()
        self.env['dist.assignment.history']._dist_record_assignment(distributor, 'region', region=self.region_id)
        distributor._message_log(body=_('Distributor account created.'))
        return {'type': 'ir.actions.act_window', 'res_model': 'dist.distributor', 'res_id': distributor.id,
                'view_mode': 'form', 'target': 'current'}

    def action_reactivate(self):
        """SM-08-T04 / FR-DST-04: user active with a new initial password, state new, must change
        the password at next login (enforced by the API, Step 7)."""
        self.ensure_one()
        self.env['dist.distributor']._dist_check_account_authority()
        distributor = self.distributor_id
        if self.mode != 'reactivate' or not distributor or distributor.account_state != 'deactivated':
            if distributor:
                raise UserError(_('Only a deactivated account can be reactivated (%(distributor)s is %(state)s).',
                                  distributor=distributor.display_name, state=dist_state_label(distributor, 'account_state')))
            raise UserError(_('Choose the deactivated distributor to reactivate.'))
        _check_password_policy(self.password)
        password = self.password
        self._dist_clear_password()
        distributor.user_id.write({'active': True, 'password': password})
        distributor._dist_system().write({'account_state': 'new', 'password_changed': False})
        distributor._message_log(body=_('Account reactivated with a new initial password.'))
        return {'type': 'ir.actions.act_window_close'}
