from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from .dist_common import dist_state_label

ADM = 'dist_van_sales.group_dist_admin'
ACCESS_RIGHTS = 'base.group_erp_manager'
CONTACT_CREATION = 'base.group_partner_manager'


class DistDistributor(models.Model):
    """M-03 Distributor (FR-DST-01/02/03/04/05, SM-08, BR-48, X-03)."""
    _name = 'dist.distributor'
    _inherit = ['mail.thread', 'mail.activity.mixin', 'dist.protected.mixin']
    _description = 'Distributor'
    _order = 'code'
    _dist_protected_fields = ('user_id', 'account_state', 'password_changed', 'first_login_on')

    user_id = fields.Many2one('res.users', required=True, readonly=True, ondelete='restrict', index=True)
    name = fields.Char(related='user_id.name', store=True, readonly=True)
    code = fields.Char(required=True, copy=False, tracking=True)
    region_id = fields.Many2one('dist.region', required=True, tracking=True, index=True, check_company=True)
    vehicle_ids = fields.One2many('dist.vehicle', 'distributor_id', string='Vehicles')
    vehicle_id = fields.Many2one('dist.vehicle', compute='_compute_vehicle_id', store=True, index=True)
    home_warehouse_id = fields.Many2one('stock.warehouse', related='vehicle_id.home_warehouse_id', store=True, index=True)
    account_state = fields.Selection([('new', 'New'), ('active', 'Active'), ('deactivated', 'Deactivated')],
                                     required=True, default='new', readonly=True, tracking=True)
    password_changed = fields.Boolean(readonly=True)
    first_login_on = fields.Datetime(string='First login', readonly=True)   # FR-DST-05 (set by SE-25)
    last_sync_on = fields.Datetime(string='Last sync', compute='_compute_last_sync_on', store=True)
    # FR-DDY-05 / FR-MON-01: the approved devices' last reported unsynced count, readable wherever the distributor is
    # (the keeper's Start closing confirmation needs it; device records stay with ADM, SUP, AUD and the distributor)
    unsynced_count = fields.Integer(string='Unsynced items (reported)', compute='_compute_unsynced', store=True)
    unsynced_reported_on = fields.Datetime(string='Unsynced count reported on', compute='_compute_unsynced', store=True)
    phone = fields.Char()
    device_ids = fields.One2many('dist.device', 'distributor_id', string='Devices')
    history_ids = fields.One2many('dist.assignment.history', 'distributor_id', string='Assignment history')
    distributor_day_ids = fields.One2many('dist.distributor.day', 'distributor_id', string='Distributor days', readonly=True)  # M-03
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company, index=True)

    _sql_constraints = [
        ('user_uniq', 'unique(user_id)', 'This user is already a distributor.'),
        ('code_company_uniq', 'unique(company_id, code)', 'The distributor code must be unique per company.'),
    ]

    @api.depends('vehicle_ids')
    def _compute_vehicle_id(self):
        for rec in self:
            rec.vehicle_id = rec.vehicle_ids[:1]

    @api.depends('device_ids.state', 'device_ids.unsynced_count', 'device_ids.unsynced_reported_on')
    def _compute_unsynced(self):
        for rec in self:
            devices = rec.device_ids.filtered(lambda d: d.state == 'approved')
            rec.unsynced_count = sum(devices.mapped('unsynced_count'))
            dates = [d for d in devices.mapped('unsynced_reported_on') if d]
            rec.unsynced_reported_on = max(dates) if dates else False

    @api.depends('device_ids.last_sync_on')
    def _compute_last_sync_on(self):
        for rec in self:
            dates = [d for d in rec.device_ids.mapped('last_sync_on') if d]
            rec.last_sync_on = max(dates) if dates else False

    @api.model
    def _dist_check_account_authority(self):
        """F-S1-02 / W-07: Distribution Admin AND the standard user-management rights: Access Rights
        (user records) and Contact Creation (the user's partner). No elevation."""
        user = self.env.user
        if not user.has_group(ADM):
            raise AccessError(_('Only a Distribution Admin can manage distributor accounts.'))
        if not (user.has_group(ACCESS_RIGHTS) and user.has_group(CONTACT_CREATION)):
            raise AccessError(_('Managing a distributor account creates or changes a user. You need the Distribution '
                                'Admin role and the standard Administration › Access Rights and Contact Creation rights.'))

    @api.model_create_multi
    def create(self, vals_list):
        """Distributors are created by W-07 only (FR-DST-01)."""
        if not self._dist_is_system():
            raise UserError(_('Create distributors with the "New distributor" wizard.'))
        for vals in vals_list:
            if not vals.get('code'):
                company = self.env['res.company'].browse(vals.get('company_id') or self.env.company.id)
                vals['code'] = self.env['ir.sequence'].with_company(company).next_by_code('dist.distributor')
        return super().create(vals_list)

    def write(self, vals):
        """FR-DST-02 / BR-48 / DEC-103: a region change and its history entries are saved in the
        same transaction; the distributor rows are locked so competing changes serialize."""
        self._dist_check_protected_write(vals)
        if 'company_id' in vals and any(r.company_id.id != vals['company_id'] for r in self):
            raise UserError(_('The company of a distributor cannot be changed.'))
        if 'active' in vals and not vals['active'] and self.filtered('vehicle_id'):
            busy = self.filtered('vehicle_id')[0]                            # NFR-USE-02: name the blocking record
            raise UserError(_('%(distributor)s has the vehicle %(vehicle)s and cannot be archived; unassign it first.',
                              distributor=busy.display_name, vehicle=busy.vehicle_id.display_name))
        changed = self.browse()
        if 'region_id' in vals and not self._dist_is_system():
            changed = self.filtered(lambda d: d.region_id.id != vals['region_id'])
            if changed:
                self._dist_check_groups(ADM, message=_('Only a Distribution Admin can change the region of a distributor.'))
                region = self.env['dist.region'].browse(vals['region_id'])
                region.check_access_rule('read')
                changed._dist_lock()
                # write the rows (serialization point for competing region changes)
        res = super().write(vals)
        for distributor in changed:
            if distributor.region_id.company_id != distributor.company_id:
                raise UserError(_('The region %(region)s must belong to the company of the distributor %(distributor)s.',
                                  region=distributor.region_id.display_name, distributor=distributor.display_name))
            self.env['dist.assignment.history']._dist_record_assignment(distributor, 'region', region=distributor.region_id)
        return res

    def unlink(self):
        raise UserError(_('Distributors cannot be deleted; deactivate them instead.'))

    def action_deactivate(self):
        """SM-08-T03 / FR-DST-03: user archived, all device tokens revoked (timestamp), state
        deactivated. The API then answers 401 ACCOUNT_DEACTIVATED (DEC-113 P-04, SE-33)."""
        self._dist_check_account_authority()
        now = fields.Datetime.now()
        for rec in self:
            if rec.account_state not in ('new', 'active'):
                raise UserError(_('The account of %s is already deactivated.', rec.display_name))
        self.user_id.write({'active': False})
        self.device_ids._dist_system().write({'token_revoked_on': now})
        self._dist_system().write({'account_state': 'deactivated'})
        for rec in self:
            rec._message_log(body=_('Account deactivated; device tokens revoked.'))
        return True

    def action_reactivate(self):
        """SM-08-T04 / FR-DST-04: open W-07 in reactivate mode (new initial password)."""
        self.ensure_one()
        self._dist_check_account_authority()
        if self.account_state != 'deactivated':
            raise UserError(_('Only a deactivated account can be reactivated (%(distributor)s is %(state)s).',
                              distributor=self.display_name, state=dist_state_label(self, 'account_state')))
        return {
            'type': 'ir.actions.act_window', 'res_model': 'dist.distributor.account.wizard', 'view_mode': 'form',
            'target': 'new', 'name': _('Reactivate distributor account'),
            'context': {'default_mode': 'reactivate', 'default_distributor_id': self.id},
        }

    def _dist_active_distributor_days(self):
        """Distributor-days of these distributors in Open or Closing (any Business Day; FR-VEH-06)."""
        return self.env['dist.distributor.day'].search([('distributor_id', 'in', self.ids), ('state', 'in', ('open', 'closing'))])
