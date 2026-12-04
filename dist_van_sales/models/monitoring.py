"""Step 8 monitoring (FR-MON-01/02/03): kanban cards per distributor-day of Open Business Days.

Synced sales amount, number of pre-invoices, cash collected (paid at sale + collections of the day), the
distributor's last sync and reported unsynced count (written by the API, DEC-113) and the unresolved rejected sync-log
rows of that distributor and Business Day (M-18). FR-MON-02: highlighted when the last sync is older than SET-G-04
hours or rejected transactions exist. Read as the caller (record rules apply); the sync fields are limited to SUP, ADM
and AUD, who read devices and the sync log (Part 08).
"""
from datetime import timedelta

from odoo import _, fields, models

MON_GROUPS = 'dist_van_sales.group_dist_supervisor,dist_van_sales.group_dist_auditor'


class DistDistributorDayMonitoring(models.Model):
    _inherit = 'dist.distributor.day'

    mon_sales_amount = fields.Monetary('Sales', compute='_compute_monitoring')
    mon_pre_invoice_count = fields.Integer('Pre-invoice count', compute='_compute_monitoring')
    mon_cash_collected = fields.Monetary('Cash collected', compute='_compute_monitoring',
                                         help='Paid at sale plus collections of this distributor-day (not cancelled).')
    mon_last_sync_on = fields.Datetime('Last sync', related='distributor_id.last_sync_on', groups=MON_GROUPS)
    mon_unsynced_count = fields.Integer('Unsynced items', compute='_compute_monitoring_sync', groups=MON_GROUPS)
    mon_stale = fields.Boolean('Stale sync', compute='_compute_monitoring_sync', groups=MON_GROUPS,
                               help='Last sync older than the unsynced warning hours (SET-G-04).')
    sync_rejected_count = fields.Integer('Rejected transactions', compute='_compute_monitoring_sync', groups=MON_GROUPS,  # M-13
                                         help='Rejected sync-log rows of this distributor and Business Day not yet resolved.')
    mon_alert = fields.Boolean('Needs attention', compute='_compute_monitoring_sync', groups=MON_GROUPS)

    def _compute_monitoring(self):
        Invoice, Collection = self.env['dist.pre.invoice'], self.env['dist.collection']
        for day in self:
            invoices = Invoice.search([('distributor_day_id', '=', day.id), ('state', '!=', 'cancelled')])
            collections = Collection.search([('distributor_day_id', '=', day.id), ('state', '!=', 'cancelled')])
            day.mon_sales_amount = sum(invoices.mapped('amount_total'))
            day.mon_pre_invoice_count = len(invoices)
            day.mon_cash_collected = sum(invoices.mapped('amount_paid_at_sale')) + sum(collections.mapped('amount'))

    def _compute_monitoring_sync(self):
        now = fields.Datetime.now()
        Log = self.env['dist.sync.log']
        for day in self:
            devices = day.distributor_id.device_ids.filtered(lambda d: d.state == 'approved')
            day.mon_unsynced_count = sum(devices.mapped('unsynced_count'))
            last = day.distributor_id.last_sync_on
            hours = day.company_id.dist_unsynced_warning_hours or 0
            day.mon_stale = bool(day.state == 'open' and last and hours and last < now - timedelta(hours=hours))
            day.sync_rejected_count = Log.search_count([('distributor_id', '=', day.distributor_id.id),
                                                       ('business_day_id', '=', day.business_day_id.id),
                                                       ('result', '=', 'rejected'), ('resolved', '=', False)])
            day.mon_alert = day.mon_stale or bool(day.sync_rejected_count)         # FR-MON-02

    def action_open_van_stock(self):
        """FR-MON-03: the "Van stock" link opens RPT-02 for this vehicle."""
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': _('Van Stock'), 'res_model': 'dist.report.van.stock',
                'view_mode': 'tree,pivot', 'domain': [('vehicle_id', '=', self.vehicle_id.id)]}

    # ------------------------------------------------------------------ FR-NTF-03 / BR-47 (hourly)
    _DIST_UNSYNCED_PREFIX = 'Unsynced device'

    def _dist_cron_unsynced_devices(self):
        """FR-NTF-03 / BR-47 / L-DATA-05: hourly, one "Unsynced device" activity per approved device of a distributor
        with an Open distributor-day of an Open Business Day when the device has not synced for more than SET-G-04
        hours, for the supervisors of the day's warehouse (FR-NTF-02). Never repeated within the same distributor-day:
        the activity type keeps done activities, and the key is the device id. It never blocks the app."""
        atype = self.env.ref('dist_van_sales.mail_act_dist_unsynced_device')
        Activity = self.env['mail.activity'].with_context(active_test=False)
        model_id = self.env['ir.model']._get_id(self._name)
        now = fields.Datetime.now()
        created = Activity
        for day in self.search([('state', '=', 'open'), ('business_day_id.state', '=', 'open')]):
            hours = day.company_id.dist_unsynced_warning_hours
            if not hours:
                continue
            limit = now - timedelta(hours=hours)
            for device in day.distributor_id.device_ids.filtered(lambda d: d.state == 'approved'):
                since = device.last_sync_on or device.token_issued_on
                if not since or since >= limit:
                    continue
                key = '%s %s' % (self._DIST_UNSYNCED_PREFIX, device.device_uid)
                if Activity.search_count([('res_model', '=', self._name), ('res_id', '=', day.id),
                                          ('activity_type_id', '=', atype.id), ('summary', '=', key)]):
                    continue
                for user in day._dist_cash_activity_users():
                    created |= Activity.create({
                        'res_model_id': model_id, 'res_id': day.id, 'activity_type_id': atype.id, 'user_id': user.id,
                        'summary': key, 'date_deadline': fields.Date.context_today(day),
                        'note': _('No sync from device %(device)s of %(distributor)s since %(since)s (threshold %(hours)s h). '
                                  'Selling is not blocked.', device=device.device_uid,
                                  distributor=day.distributor_id.display_name, since=since, hours=hours)})
        return created

