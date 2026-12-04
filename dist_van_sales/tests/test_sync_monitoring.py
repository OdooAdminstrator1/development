"""Backend features that use the API's device data (DEC-113): FR-NTF-03 / BR-47 unsynced-device activity, FR-MON-01/02
rejected count and highlight, FR-DDY-05 Start closing confirmation, M-03 reported unsynced aggregate."""
from datetime import timedelta

from odoo import fields
from odoo.tests import tagged

from .test_step4 import Step4Common


@tagged('post_install', '-at_install')
class TestSyncMonitoring(Step4Common):

    def _silent(self, hours):
        self.dev_a.sudo()._dist_system().write({'last_sync_on': fields.Datetime.now() - timedelta(hours=hours)})

    def _alerts(self):
        atype = self.env.ref('dist_van_sales.mail_act_dist_unsynced_device')
        return self.env['mail.activity'].with_context(active_test=False).search(
            [('res_model', '=', 'dist.distributor.day'), ('res_id', '=', self.day.id), ('activity_type_id', '=', atype.id)])

    def test_unsynced_device_activity_once_per_day(self):
        """FR-NTF-03 / FR-NTF-01 / BR-47 AC: device silent 13 h with threshold 12 h and day Open → one activity for the supervisors
        of the day's warehouse, not repeated within the same distributor-day (also after it was marked done); selling
        is not blocked."""
        self.c1.dist_unsynced_warning_hours = 12
        self._silent(13)
        Day = self.env['dist.distributor.day']
        Day._dist_cron_unsynced_devices()
        alerts = self._alerts()
        expected = self.day._dist_cash_activity_users()                # FR-NTF-02: SUP of the day's warehouse
        self.assertTrue(self.sup in expected and self.adm not in expected)
        self.assertEqual(alerts.user_id, expected)
        self.assertTrue(all('UID-A' in a.summary for a in alerts))
        Day._dist_cron_unsynced_devices()
        self.assertEqual(self._alerts(), alerts)                     # not repeated
        alerts.action_feedback(feedback='seen')
        Day._dist_cron_unsynced_devices()
        self.assertEqual(len(self._alerts()), len(expected))         # done, kept, still not repeated
        self.assertEqual(self._sale(1).state, 'synced')              # BR-47: the app still sells

    def test_recent_sync_or_closing_day_no_activity(self):
        """FR-NTF-03: no activity when the device synced within the threshold, or when the day is not Open."""
        self.c1.dist_unsynced_warning_hours = 12
        self._silent(1)
        self.env['dist.distributor.day']._dist_cron_unsynced_devices()
        self.assertFalse(self._alerts())
        self._silent(30)
        self.day.with_user(self.whk).action_start_closing()
        self.env['dist.distributor.day']._dist_cron_unsynced_devices()
        self.assertFalse(self._alerts())

    def test_monitoring_rejected_count_and_highlight(self):
        """FR-MON-01 / FR-MON-02: rejected unresolved sync-log rows of the distributor and BD are counted and
        highlight the card; resolving them clears it."""
        item = {'type': 'pre_invoice', 'client_uuid': 'mon-1', 'business_day_id': self.bd.id}
        log = self.env['dist.sync.log']._se26_write(self.dev_a, self.d1, item, 'rejected', 'DAY_LOCKED', 'locked', self.bd)
        card = self.day.with_user(self.sup)
        self.assertEqual((card.sync_rejected_count, card.mon_alert), (1, True))
        log.with_user(self.sup).action_mark_resolved()
        card.invalidate_recordset()
        self.assertEqual((card.sync_rejected_count, card.mon_alert), (0, False))
        self.c1.dist_unsynced_warning_hours = 12
        self.dev_a.sudo()._dist_system().write({'last_sync_on': fields.Datetime.now() - timedelta(hours=20)})
        card.invalidate_recordset()
        self.assertTrue(card.mon_stale and card.mon_alert)

    def test_start_closing_confirmation(self):
        """FR-DDY-05 AC: the form button first shows the app's last sync time and last reported unsynced count; the
        keeper confirms and the day starts closing."""
        when = fields.Datetime.now() - timedelta(hours=2)
        self.dev_a.sudo()._dist_system().write({'last_sync_on': when, 'unsynced_count': 4, 'unsynced_reported_on': when})
        action = self.day.with_user(self.whk).with_context(dist_ask_start_closing=True).action_start_closing()
        self.assertEqual(action['res_model'], 'dist.start.closing.wizard')
        self.assertEqual(self.day.state, 'open')
        wizard = self.env['dist.start.closing.wizard'].with_user(self.whk).create({'day_id': self.day.id})
        self.assertEqual((wizard.last_sync_on, wizard.unsynced_count), (when, 4))
        wizard.action_confirm()
        self.assertEqual(self.day.state, 'closing')

    def test_reported_aggregate_on_distributor(self):
        """M-03 aggregate: the approved devices' reported unsynced count, readable by the keeper (no device ACL)."""
        self.dev_a.sudo()._dist_system().write({'unsynced_count': 5, 'unsynced_reported_on': fields.Datetime.now()})
        self.assertEqual(self.d1.with_user(self.whk).unsynced_count, 5)
        self.dev_a.sudo()._dist_system().write({'state': 'blocked'})
        self.assertEqual(self.d1.unsynced_count, 0)

    def test_sync_log_menu(self):
        """L-MENU-10 / FR-MON-04: Monitoring › Sync Log for SUP, ADM (through SUP) and AUD, default filter Rejected –
        unresolved; keepers read the log but have no menu."""
        menu = self.env.ref('dist_van_sales.menu_dist_sync_log')
        self.assertEqual(menu.parent_id, self.env.ref('dist_van_sales.menu_dist_monitoring'))
        self.assertEqual(set(menu.groups_id), {self.env.ref('dist_van_sales.group_dist_supervisor'),
                                                self.env.ref('dist_van_sales.group_dist_auditor')})
        self.assertIn("'search_default_rejected_unresolved': 1", menu.action.context)
        self.assertTrue(self.env['dist.sync.log'].with_user(self.whk).check_access_rights('read'))
