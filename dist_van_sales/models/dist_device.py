from odoo import _, api, fields, models
from odoo.exceptions import UserError
from .dist_common import dist_state_label

ADM = 'dist_van_sales.group_dist_admin'
SUP = 'dist_van_sales.group_dist_supervisor'


class DistDevice(models.Model):
    """M-08 Mobile device — administrator transitions (FR-DEV-01…04, SM-09-T03/T04/T05, BR-46,
    FLD-06). Devices are created by the app login (SM-09-T01/T02, Step 7); token validation and
    the 401 answers come with the API (Q-09)."""
    _name = 'dist.device'
    _inherit = ['mail.thread', 'mail.activity.mixin', 'dist.protected.mixin']
    _description = 'Distributor Device'
    _order = 'distributor_id, id'
    _rec_name = 'device_uid'
    _dist_protected_fields = ('distributor_id', 'device_uid', 'state', 'bound_on', 'approved_by_id', 'token_hash',
                              'token_issued_on', 'token_revoked_on', 'last_sync_on', 'unsynced_count', 'block_reason',
                              'model', 'os_version', 'app_version', 'unsynced_reported_on', 'released_on',
                              'released_by_id', 'released_device_uid')

    distributor_id = fields.Many2one('dist.distributor', required=True, index=True, ondelete='restrict')
    device_uid = fields.Char(string='Device ID', required=True)
    model = fields.Char()
    os_version = fields.Char(string='OS version')
    app_version = fields.Char()
    state = fields.Selection([('pending', 'Pending'), ('approved', 'Approved'), ('blocked', 'Blocked')],
                             required=True, default='pending', tracking=True, index=True)
    bound_on = fields.Datetime()
    approved_by_id = fields.Many2one('res.users')
    token_hash = fields.Char(groups='base.group_system', copy=False)  # FLD-06
    token_issued_on = fields.Datetime()
    token_revoked_on = fields.Datetime()
    last_sync_on = fields.Datetime(string='Last sync')
    unsynced_count = fields.Integer(string='Unsynced items')
    unsynced_reported_on = fields.Datetime(string='Unsynced count reported on')   # DEC-113 (SE-27)
    block_reason = fields.Char()
    # FR-DEV-05 Release phone (DEC-113 P-04): the record and its history stay; the phone may register again
    released_on = fields.Datetime(readonly=True)
    released_by_id = fields.Many2one('res.users', readonly=True)
    released_device_uid = fields.Char(string='Released device ID', readonly=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company, index=True)

    _sql_constraints = [('device_uid_uniq', 'unique(device_uid)', 'This device is already registered.'),
                        ('token_hash_uniq', 'unique(token_hash)', 'Token hash collision.')]   # DEC-113 D-05

    def init(self):
        # BR-46: at most one approved device per distributor (database-enforced; DDL only)
        self.env.cr.execute("CREATE UNIQUE INDEX IF NOT EXISTS dist_device_one_approved_idx "
                            "ON dist_device (distributor_id) WHERE state = 'approved'")

    @api.model_create_multi
    def create(self, vals_list):
        self._dist_check_protected_create(vals_list, fields=('state', 'token_hash', 'approved_by_id', 'bound_on'))
        return super().create(vals_list)

    def write(self, vals):
        self._dist_check_protected_write(vals)
        return super().write(vals)

    def unlink(self):
        raise UserError(_('Devices cannot be deleted; block them instead.'))

    def action_approve(self):
        """SM-09-T03 / FR-DEV-02 / BR-46: the distributor's previously approved device becomes
        blocked ("Replaced") and its token is revoked; no token is issued here (the device logs in
        again, Step 7)."""
        self._dist_check_groups(ADM, message=_('Only a Distribution Admin can approve devices.'))
        now = fields.Datetime.now()
        for device in self:
            if device.state != 'pending':
                raise UserError(_('Only a pending device can be approved (%(device)s is %(state)s).',
                                  device=device.device_uid, state=dist_state_label(device)))
            device.distributor_id._dist_lock()
            previous = self.search([('distributor_id', '=', device.distributor_id.id), ('state', '=', 'approved')])
            previous._dist_system().write({'state': 'blocked', 'block_reason': _('Replaced'), 'token_revoked_on': now})
            for old in previous:
                old._message_log(body=_('Blocked: replaced by device %s.', device.device_uid))
            device._dist_system().write({'state': 'approved', 'approved_by_id': self.env.uid, 'bound_on': now})
            device._message_log(body=_('Device approved.'))
        return True

    def action_open_block(self):
        self._dist_check_groups(ADM, message=_('Only a Distribution Admin can block devices.'))
        return {'type': 'ir.actions.act_window', 'res_model': 'dist.device.block.wizard', 'view_mode': 'form',
                'target': 'new', 'name': _('Block device'), 'context': {'default_device_ids': self.ids}}

    _DIST_BLOCKED_PREFIX = 'Blocked device'

    def _dist_block(self, reason):
        """SM-09-T04 / FR-DEV-03: token revoked now; the last reported unsynced count goes to the chatter, and a newly
        blocked device gets one "Distribution" activity per supervisor of the distributor's home warehouse (DEC-116,
        D-27). The distributor lock serializes two blocks of the same device: the second sees it blocked and is
        refused, so a retried block creates no second activity (FR-NTF-05)."""
        self._dist_check_groups(ADM, message=_('Only a Distribution Admin can block devices.'))
        if not (reason or '').strip():
            raise UserError(_('A reason is required to block a device.'))
        self.mapped('distributor_id')._dist_lock()
        now = fields.Datetime.now()
        for device in self:
            if device.state not in ('approved', 'pending'):
                raise UserError(_('The device %s is already blocked.', device.device_uid))
            device._dist_system().write({'state': 'blocked', 'block_reason': reason, 'token_revoked_on': now})
            device._message_log(body=_('Blocked: %(reason)s. Last reported unsynced items: %(count)s.',
                                       reason=reason, count=device.unsynced_count))
            device._dist_blocked_activity(reason, now)
        return True

    def _dist_blocked_users(self):
        """FR-NTF-02 / DEC-116 D-27: active internal users holding SUP (directly or through ADM) of the device's company
        whose allowed warehouses contain the distributor's home warehouse."""
        self.ensure_one()
        warehouse = self.distributor_id.home_warehouse_id
        if not warehouse:
            return self.env['res.users']
        return self.env.ref(SUP).users.filtered(lambda u: u.active and not u.share and self.company_id in u.company_ids
                                                and warehouse in u.dist_allowed_warehouse_ids)

    def _dist_blocked_activity(self, reason, blocked_on):
        """D-27: one activity per recipient and block. Key: type, device, summary "Blocked device <phone id> <block
        time>"; an existing activity with that key (done ones included) is never created again."""
        self.ensure_one()
        atype = self.env.ref('dist_van_sales.mail_act_distribution')
        key = '%s %s %s' % (self._DIST_BLOCKED_PREFIX, self.device_uid, fields.Datetime.to_string(blocked_on))
        Activity = self.env['mail.activity'].with_context(active_test=False)
        existing = Activity.search([('res_model', '=', self._name), ('res_id', '=', self.id),
                                    ('activity_type_id', '=', atype.id), ('summary', '=', key)]).mapped('user_id')
        if self.unsynced_reported_on:
            count = _('%(count)s unsent item(s) reported on %(when)s', count=self.unsynced_count,
                      when=fields.Datetime.to_string(self.unsynced_reported_on))
        else:
            count = _('no unsent count reported')
        note = _('Device %(device)s of %(distributor)s was blocked: %(reason)s. Last report from the phone: %(count)s. '
                 'Follow up on sales the phone may not have sent.', device=self.device_uid,
                 distributor=self.distributor_id.display_name, reason=reason, count=count)
        model_id = self.env['ir.model']._get_id(self._name)
        for user in self._dist_blocked_users() - existing:
            Activity.create({'res_model_id': model_id, 'res_id': self.id, 'activity_type_id': atype.id,
                             'user_id': user.id, 'summary': key, 'note': note,
                             'date_deadline': fields.Date.context_today(self)})

    def action_unblock(self):
        """SM-09-T05 / FR-DEV-04: only when the distributor has no other approved device; the
        device has no valid token until it logs in again."""
        self._dist_check_groups(ADM, message=_('Only a Distribution Admin can unblock devices.'))
        now = fields.Datetime.now()
        for device in self:
            if device.state != 'blocked':
                raise UserError(_('Only a blocked device can be unblocked (%(device)s is %(state)s).',
                                  device=device.device_uid, state=dist_state_label(device)))
            if device.released_on:
                raise UserError(_('The device %s was released; the phone registers again as a new device.', device.device_uid))
            device.distributor_id._dist_lock()
            approved = self.search([('distributor_id', '=', device.distributor_id.id), ('state', '=', 'approved')], limit=1)
            if approved:                                                     # NFR-USE-02: name the blocking record
                raise UserError(_('%(distributor)s already has an approved device (%(device)s); block it first.',
                                  distributor=device.distributor_id.display_name, device=approved.device_uid))
            device._dist_system().write({'state': 'approved', 'block_reason': False,
                                         'token_revoked_on': device.token_revoked_on or now})
            device._message_log(body=_('Device unblocked; it must log in again.'))
        return True

    def action_open_release(self):
        """FR-DEV-05 Release phone (DEC-113 P-04): ADM, blocked devices only; opens the confirmation."""
        self._dist_check_groups(ADM, message=_('Only a Distribution Admin can release a phone.'))
        self.ensure_one()
        self._dist_check_releasable()
        return {'type': 'ir.actions.act_window', 'res_model': 'dist.device.release.wizard', 'view_mode': 'form',
                'target': 'new', 'name': _('Release phone'), 'context': {'default_device_id': self.id}}

    def _dist_check_releasable(self):
        for device in self:
            if device.state != 'blocked':
                raise UserError(_('Only a blocked device can be released (%(device)s is %(state)s). Block it first.',
                                  device=device.device_uid, state=dist_state_label(device)))
            if device.released_on:
                raise UserError(_('The device %s is already released.', device.device_uid))

    def _dist_release(self, override=False):
        """FR-DEV-05 / DEC-113 P-04. A positive last reported unsent count needs ``override`` (shown with its report
        time, logged). A zero, missing or stale count proves nothing about the phone; the confirmation says so.
        Releasing never touches the phone's local data: the server only frees the phone id."""
        self._dist_check_groups(ADM, message=_('Only a Distribution Admin can release a phone.'))
        self.ensure_one()
        self._dist_lock()
        self._dist_check_releasable()
        count, reported = self.unsynced_count, self.unsynced_reported_on
        if count > 0 and not override:
            raise UserError(_('The phone last reported %(count)s unsent item(s) on %(when)s. Releasing it needs the '
                              'explicit override.', count=count, when=reported or _('an unknown time')))
        phone_id = self.device_uid   # not 'uid': _() reads a local of that name
        self._dist_system().write({'released_device_uid': phone_id, 'device_uid': 'released:%s' % self.id,
                                   'released_on': fields.Datetime.now(), 'released_by_id': self.env.uid})
        if override and count > 0:
            body = _('Phone released with override: last reported unsent items %(count)s on %(when)s. Device ID %(uid)s.',
                     count=count, when=reported or _('unknown time'), uid=phone_id)
        else:
            body = _('Phone released. Last reported unsent items: %(count)s on %(when)s (not proof that the phone has no '
                     'unsent work). Device ID %(uid)s.', count=count, when=reported or _('never'), uid=phone_id)
        self._message_log(body=body)
        return True
