from datetime import datetime, time, timedelta

import pytz

from odoo import _, api, fields, models
from odoo.exceptions import UserError

ADM = 'dist_van_sales.group_dist_admin'
SUP = 'dist_van_sales.group_dist_supervisor'
# FR-SET-04 keys needed to open a Business Day (Q-S3-12: pricelist, Distribution Customer, tax)
BD_SETTINGS = ['dist_pricelist_id', 'dist_customer_id', 'dist_sales_tax_id']


class DistBusinessDay(models.Model):
    """M-12 Business Day (SM-01, FR-BD-01/02/03/05, BR-07, BR-10, SDD-03, SDD-24).

    Close (SM-01-T02, FR-BD-04) is not available in this version: its guards must evaluate every
    distributor-day and transfer of the company, also those hidden from a warehouse-scoped
    Supervisor, and need the company-wide fact interface under review (Q-S3-04, A-16), plus the
    Day SO condition of Step 6 (DEC-106).
    """
    _name = 'dist.business.day'
    _inherit = ['mail.thread', 'mail.activity.mixin', 'dist.protected.mixin']
    _description = 'Business Day'
    _order = 'date desc, id desc'
    _dist_protected_fields = ('name', 'date', 'state', 'opened_by_id', 'opened_on', 'closed_by_id', 'closed_on',
                              'company_id', 'dist_lock_seq')

    name = fields.Char(compute='_compute_name', store=True, readonly=True)
    date = fields.Date(required=True, readonly=True, index=True)
    state = fields.Selection([('open', 'Open'), ('closed', 'Closed')], required=True, default='open', readonly=True,
                             tracking=True, index=True)
    opened_by_id = fields.Many2one('res.users', required=True, readonly=True)
    opened_on = fields.Datetime(required=True, readonly=True)
    closed_by_id = fields.Many2one('res.users', readonly=True)
    closed_on = fields.Datetime(readonly=True)
    open_days = fields.Integer(compute='_compute_open_days')
    # BR-03: a Business Day may stay open several days; it is overdue after SET-G-05 days (overdue cron).
    is_overdue = fields.Boolean(compute='_compute_open_days', search='_search_is_overdue')
    distributor_day_ids = fields.One2many('dist.distributor.day', 'business_day_id', string='Distributor-days')
    distributor_day_count = fields.Integer(compute='_compute_distributor_day_count')
    company_id = fields.Many2one('res.company', required=True, readonly=True, index=True)
    dist_lock_seq = fields.Integer(string='Lock revision', readonly=True, copy=False, default=0)

    _sql_constraints = [('date_company_uniq', 'unique(company_id, date)', 'A Business Day already exists for this date.')]

    @api.depends('date')
    def _compute_name(self):
        for bd in self:
            bd.name = 'BD-%s' % bd.date.isoformat() if bd.date else False

    @api.depends('date', 'state', 'closed_on')
    def _compute_open_days(self):
        """M-12 open_days / is_overdue (SDD-03, DEC-116 D-19): today and the close date are taken in the company
        working calendar's timezone (then UTC), whatever the reader's timezone."""
        now = pytz.utc.localize(datetime.utcnow())
        for bd in self:
            tz = pytz.timezone(bd.company_id.resource_calendar_id.tz or 'UTC')
            end = pytz.utc.localize(bd.closed_on) if bd.closed_on else now
            end = end.astimezone(tz).date()
            bd.open_days = (end - bd.date).days + 1 if bd.date else 0
            bd.is_overdue = bd.state == 'open' and bd.open_days > bd.company_id.dist_max_open_days

    def _search_is_overdue(self, operator, value):
        ids = self.search([('state', '=', 'open')]).filtered('is_overdue').ids
        positive = (operator == '=' and value) or (operator == '!=' and not value)
        return [('id', 'in' if positive else 'not in', ids)]

    def _compute_distributor_day_count(self):
        for bd in self:
            bd.distributor_day_count = len(bd.distributor_day_ids)

    # ------------------------------------------------------------------ open (SM-01-T01)
    @api.model
    def _dist_company_has_open_bd(self, company):
        """SE-07 ``business_day.company_facts``, settings check (DEC-107, A-16b). The caller (FR-SET-05
        in res.company.write) has checked its settings authority, the company scope and holds the
        company coordination lock. Returns only a Boolean for that one company."""
        company.ensure_one()
        facts = self.sudo()  # SE-07 business_day.company_facts (DEC-107, FR-SET-05 Boolean only)
        return bool(facts.search_count([('company_id', '=', company.id), ('state', '=', 'open')], limit=1))

    def _dist_today(self, company):
        """SDD-03: today in the opening user's timezone; fallback company calendar tz, then UTC (Q-S3-09)."""
        tz_name = self.env.user.tz or company.resource_calendar_id.tz or 'UTC'
        return datetime.now(pytz.timezone(tz_name)).date()

    # FR-BD-02 / INT-ODOO-07 / ASM-04: public holidays are maintained in standard Odoo as company-wide
    # resource.calendar.leaves (SDD-24).
    @api.model
    def _dist_public_holiday(self, company, day):
        """SDD-24 / BR-07: a leave without resource, company = this or empty, calendar = company
        calendar or empty, whose interval intersects the date in the company calendar timezone
        (Q-S3-09 default: intersects, partial-day leaves included)."""
        tz = pytz.timezone(company.resource_calendar_id.tz or 'UTC')
        start = tz.localize(datetime.combine(day, time.min)).astimezone(pytz.utc).replace(tzinfo=None)
        end = tz.localize(datetime.combine(day + timedelta(days=1), time.min)).astimezone(pytz.utc).replace(tzinfo=None)
        calendar = company.resource_calendar_id
        return self.env['resource.calendar.leaves'].search([
            ('resource_id', '=', False), ('company_id', 'in', [company.id, False]),
            ('calendar_id', 'in', [calendar.id, False] if calendar else [False]),
            ('date_from', '<', end), ('date_to', '>', start)], limit=1)

    @api.model
    def action_open_today(self):
        """SM-01-T01 / FR-BD-01/02/03: SUP and ADM open today's Business Day; no date input."""
        self._dist_check_groups(SUP, ADM, message=_('Only a Supervisor or a Distribution Admin can open a Business Day.'))
        company = self.env.company
        # FR-SET-05: lock + bump the company coordination row before reading settings or BDs, so a
        # concurrent SET-G-01/02 save and this opening serialize in both orders (40001 + retry)
        self.env['dist.company.state']._dist_lock(company)
        # a settings save committed after this snapshot modified the company row: 40001 here
        self.env.cr.execute('SELECT id FROM res_company WHERE id = %s FOR UPDATE', [company.id])
        company.invalidate_recordset(BD_SETTINGS)
        company._dist_check_settings(BD_SETTINGS)          # FR-SET-04 / G3
        today = self._dist_today(company)
        existing = self.search([('company_id', '=', company.id), ('date', '=', today)], limit=1)
        if existing:                                        # G1
            # FR-BD-03: one Business Day per company and date.
            raise UserError(_('Business Day %s already exists.', existing.name))
        holiday = self._dist_public_holiday(company, today)
        if holiday:                                         # G2
            raise UserError(_('Today is a public holiday (%s).', holiday.name or today))
        bd = self._dist_system().create({
            'date': today, 'state': 'open', 'opened_by_id': self.env.uid, 'opened_on': fields.Datetime.now(),
            'company_id': company.id})
        return {'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': bd.id, 'view_mode': 'form',
                'target': 'current'}

    @api.model_create_multi
    def create(self, vals_list):
        if not self._dist_is_system():
            raise UserError(_('Use "Open Today\'s Business Day" to open a Business Day.'))
        return super().create(vals_list)

    def write(self, vals):
        self._dist_check_protected_write(vals)
        closed = self.filtered(lambda b: b.state == 'closed')
        if not self._dist_is_system() and closed and set(vals) - {'message_follower_ids', 'activity_ids'}:
            raise UserError(_('The Business Day %s is closed and read-only.', closed[0].name))  # FR-BD-05
        return super().write(vals)

    def unlink(self):
        raise UserError(_('Business Days cannot be deleted.'))

    # ------------------------------------------------------------------ FR-BD-08 / FR-NTF-04 (Step 8)
    _DIST_OVERDUE_SUMMARY = 'Overdue Business Day'

    @api.model
    def _dist_cron_overdue_activities(self):
        """Daily scheduled action: for every Open BD whose open duration exceeds SET-G-05, one "Distribution"
        activity per active supervisor of its company per day (FR-NTF-02: a BD has no warehouse, so every
        supervisor of the company; ADM implies SUP). De-duplication uses the activity itself (FR-NTF-05, DEC-116
        D-26): no new one when an activity with the same key and today's deadline exists, done ones included (the
        type keeps them). "Today" is taken in the company calendar timezone (DEC-116 D-19)."""
        activity_type = self.env.ref('dist_van_sales.mail_act_distribution')
        group = self.env.ref(SUP)
        Activity = self.env['mail.activity'].with_context(active_test=False)
        model_id = self.env['ir.model']._get_id(self._name)
        created = Activity
        for bd in self.search([('state', '=', 'open')]):
            tz = bd.company_id.resource_calendar_id.tz or 'UTC'
            bd = bd.with_context(tz=tz)
            bd.invalidate_recordset(['open_days', 'is_overdue'])
            if not bd.is_overdue:
                continue
            today = fields.Date.context_today(bd)
            users = group.users.filtered(lambda u: u.active and bd.company_id in u.company_ids)
            existing = Activity.search([('res_model', '=', self._name), ('res_id', '=', bd.id),
                                        ('activity_type_id', '=', activity_type.id), ('summary', '=', self._DIST_OVERDUE_SUMMARY),
                                        ('date_deadline', '=', today)])
            for user in users - existing.mapped('user_id'):
                created |= Activity.create({
                    'res_model_id': model_id, 'res_id': bd.id, 'activity_type_id': activity_type.id, 'user_id': user.id,
                    'summary': self._DIST_OVERDUE_SUMMARY, 'date_deadline': today,
                    'note': _('Business Day %(bd)s has been open for %(days)s days (limit %(limit)s).', bd=bd.name,
                              days=bd.open_days, limit=bd.company_id.dist_max_open_days)})
        return created

    def _dist_close_lock(self):
        """L2 close prefix (Q-S6-02, approved in assignment 21): company coordination row (M-19, bumped),
        then the Business Day (versioned), after the caller's read access. Close takes nothing after the BD,
        so it cannot form a cycle with a later-collection payment (BD → day → collections). Close itself
        stays refused until every SM-01-T02 condition (including Q-S6-01) is approved and enforceable."""
        self.ensure_one()
        self.check_access_rule('read')
        self.env['dist.company.state']._dist_lock(self.company_id)
        self._dist_lock_versioned()

    day_state_summary = fields.Char(compute='_compute_day_state_summary', string='Days per state')

    def _compute_day_state_summary(self):
        """L-VIEW-01: count of the caller-readable distributor-days per state."""
        labels = dict(self.env['dist.distributor.day']._fields['state']._description_selection(self.env))
        for bd in self:
            groups = self.env['dist.distributor.day'].read_group([('business_day_id', '=', bd.id)], ['state'], ['state'])
            bd.day_state_summary = ' · '.join('%s %s' % (labels.get(g['state']), g['state_count']) for g in groups) or False

    def _dist_list_action(self, name, model, domain):
        return {'type': 'ir.actions.act_window', 'name': name, 'res_model': model, 'view_mode': 'tree,form', 'domain': domain}

    def action_open_pre_invoices(self):
        """FR-BD-06 smart buttons (records the caller can read)."""
        self.ensure_one()
        return self._dist_list_action(_('Pre-invoices'), 'dist.pre.invoice', [('business_day_id', '=', self.id)])

    def action_open_collections(self):
        self.ensure_one()
        return self._dist_list_action(_('Collections'), 'dist.collection', [('business_day_id', '=', self.id)])

    def action_open_transfers(self):
        self.ensure_one()
        return self._dist_list_action(_('Transfers'), 'stock.picking', [('dist_business_day_id', '=', self.id)])

    def action_open_distributor_days(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': _('Distributor-days'), 'res_model': 'dist.distributor.day',
                'view_mode': 'tree,form', 'domain': [('business_day_id', '=', self.id)],
                'context': {'default_business_day_id': self.id}}
