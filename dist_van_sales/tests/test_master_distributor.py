import logging
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from .common import DistMasterCommon, SUP

PASSWORD = 'Initial1'


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.messages = []

    def emit(self, record):
        try:
            self.messages.append(record.getMessage())
        except Exception:  # noqa: BLE001
            self.messages.append(str(record.msg))


@tagged('post_install', '-at_install')
class TestDistributorAccount(DistMasterCommon):
    """M-03, L-CST-M-03, X-03, W-07, SM-08-T01/T03/T04, FR-DST-01/02/03/04/05, BR-31 (Q-10), BR-48,
    M-05, SE-05 (DEC-103), F-S1-02, FR-SEC-03."""

    def _wizard(self, user, **vals):
        base = {'name': 'New Dist', 'login': 'dist_new', 'password': 'Secret9X', 'region_id': self.r1.id}
        base.update(vals)
        return self.env['dist.distributor.account.wizard'].with_user(user).create(base)

    def test_w07_creates_portal_distributor_and_history(self):
        """FR-DST-01 / SM-08-T01 / CON-D-07 / OOS-31: portal user with exactly portal + Distributor, share=True, state
        new, code from the sequence, first region history entry (SE-05) in the same transaction."""
        d = self.d1
        user = d.user_id
        self.assertTrue(user.share)
        self.assertFalse(user.has_group('base.group_user'))
        self.assertEqual(set(user.groups_id.ids),
                         {self.env.ref('base.group_portal').id, self.env.ref('dist_van_sales.group_dist_distributor').id})
        self.assertEqual(d.account_state, 'new')
        self.assertTrue(d.code.startswith('D-'))
        self.assertEqual(user.dist_distributor_ids, d)  # X-03
        hist = d.history_ids.filtered(lambda h: h.assignment_type == 'region')  # the vehicle row is a fixture
        self.assertEqual(len(hist), 1)
        self.assertEqual((hist.assignment_type, hist.region_id, hist.date_to, hist.changed_by_id),
                         ('region', self.r1, False, self.adm_um))

    def test_w07_authority(self):
        """F-S1-02: ADM without Access Rights, Access Rights without ADM, SUP and Settings admin are
        refused with a clear message; nothing is created."""
        for user in (self.adm, self.erp_mgr, self.sup, self.sysadmin):
            with self.assertRaises(AccessError, msg=user.login) as cm:
                self._wizard(user).action_create_account()
            self.assertTrue('Distribution Admin' in str(cm.exception), str(cm.exception))
        with self.assertRaises(AccessError) as cm:
            self.env['dist.distributor.account.wizard'].with_user(self.adm).create({'name': 'x'})
        self.assertIn('Access Rights', str(cm.exception))
        ar_only = new_test_user(self.env, login='dist_adm_ar', groups='dist_van_sales.group_dist_admin,base.group_erp_manager')
        with self.assertRaises(AccessError) as cm:  # Access Rights without Contact Creation
            self._wizard(ar_only).action_create_account()
        self.assertIn('Contact Creation', str(cm.exception))
        self.assertFalse(self.env['res.users'].with_context(active_test=False).search([('login', '=', 'dist_new')]))
        self.assertFalse(self.adm.has_group('base.group_erp_manager'))

    def test_w07_password_policy_and_cleared(self):
        """BR-31 (Q-10): weak passwords refused; the password is cleared from the wizard and appears
        in no chatter message and no log record."""
        for weak in ('abc12345', 'ABC12345', 'Abcdefgh', 'Ab1'):
            with self.assertRaises(UserError, msg=weak):
                self._wizard(self.adm_um, password=weak, login='weak_%s' % len(weak)).action_create_account()
        handler = _Capture()
        logging.getLogger().addHandler(handler)
        try:
            wiz = self._wizard(self.adm_um, password='Str0ngPass', login='dist_pw')
            action = wiz.action_create_account()
        finally:
            logging.getLogger().removeHandler(handler)
        self.assertFalse(wiz.password)
        distributor = self.env['dist.distributor'].browse(action['res_id'])
        bodies = ' '.join(distributor.message_ids.mapped('body')) + ' '.join(distributor.user_id.partner_id.message_ids.mapped('body'))
        self.assertNotIn('Str0ngPass', bodies)
        self.assertFalse([m for m in handler.messages if 'Str0ngPass' in m])

    def test_w07_duplicate_login(self):
        with self.assertRaises(UserError) as cm:
            self._wizard(self.adm_um, login='dist_d1').action_create_account()
        self.assertIn('dist_d1', str(cm.exception))

    def test_w07_rollback_on_history_failure(self):
        """DEC-103: if the history entry cannot be written, neither the user nor the distributor exists."""
        History = type(self.env['dist.assignment.history'])
        with patch.object(History, '_dist_record_assignment', side_effect=UserError('history failure')):
            with self.assertRaises(UserError):
                self._wizard(self.adm_um, login='dist_rollback').action_create_account()
        self.assertFalse(self.env['res.users'].with_context(active_test=False).search([('login', '=', 'dist_rollback')]))
        self.assertFalse(self.env['dist.distributor'].with_context(active_test=False).search([('name', '=', 'New Dist')]))

    def test_direct_create_refused(self):
        """Distributors are created by W-07 only, also for ADM by RPC."""
        portal = new_test_user(self.env, login='dist_portal_x', groups='base.group_portal')
        with self.assertRaises(UserError):
            self.env['dist.distributor'].with_user(self.adm).create({'user_id': portal.id, 'region_id': self.r1.id, 'code': 'X'})

    def test_region_change_writes_history(self):
        """FR-DST-02 / BR-48 / SE-05: the open region row is closed and a new one opened at the same time."""
        self.d1.with_user(self.adm).region_id = self.r2
        rows = self.d1.history_ids.filtered(lambda h: h.assignment_type == 'region').sorted('id')
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].region_id, self.r1)
        self.assertEqual(rows[0].date_to, rows[1].date_from)
        self.assertEqual((rows[1].region_id, rows[1].date_to, rows[1].changed_by_id), (self.r2, False, self.adm))
        self.d1.with_user(self.adm).write({'region_id': self.r2.id, 'phone': '1'})  # unchanged region: no new row
        self.assertEqual(len(self.d1.history_ids.filtered(lambda h: h.assignment_type == 'region')), 2)

    def test_region_change_rollback_on_history_failure(self):
        History = type(self.env['dist.assignment.history'])
        with patch.object(History, '_dist_record_assignment', side_effect=UserError('history failure')):
            with self.assertRaises(UserError):
                self.d1.with_user(self.adm).region_id = self.r2
        self.env.invalidate_all()
        self.assertEqual(self.d1.region_id, self.r1)
        self.assertEqual(len(self.d1.history_ids.filtered(lambda h: h.assignment_type == 'region')), 1)

    def test_region_change_rights_and_company(self):
        """Only ADM changes regions; a region of another company is refused."""
        for user in (self.sup, self.whk, self.acc):
            with self.assertRaises(AccessError, msg=user.login):
                self.d1.with_user(user).region_id = self.r2
        with self.assertRaises(AccessError):
            self.d1.with_user(self.adm).region_id = self.r_c2

    def test_history_is_read_only(self):
        """M-05 (DEC-103): no create/write for users (ACL R), no delete for anyone; company isolation."""
        hist = self.d1.history_ids
        with self.assertRaises(AccessError):
            self.env['dist.assignment.history'].with_user(self.adm).create({
                'distributor_id': self.d1.id, 'assignment_type': 'region', 'region_id': self.r2.id,
                'date_from': '2026-01-01', 'changed_by_id': self.adm.id, 'company_id': self.c1.id})
        with self.assertRaises(AccessError):
            hist.with_user(self.adm).write({'date_to': '2026-01-01'})
        with self.assertRaises(UserError):
            hist.sudo().unlink()
        c2_rows = self.env['dist.assignment.history'].sudo().create({
            'distributor_id': self.d1.id, 'assignment_type': 'region', 'region_id': self.r_c2.id,
            'date_from': '2026-01-01', 'changed_by_id': self.adm.id, 'company_id': self.c2.id})  # FIXTURE-ONLY
        self.assertNotIn(c2_rows, self.env['dist.assignment.history'].with_user(self.adm).search([]))
        for user in (self.csh, self.acc):
            with self.assertRaises(AccessError, msg=user.login):
                self.env['dist.assignment.history'].with_user(user).search([])
        self.assertTrue(self.env['dist.assignment.history'].with_user(self.aud).search([]))

    def test_record_assignment_requires_admin(self):
        """SE-05 body refuses a non-ADM caller even if called in-process."""
        with self.assertRaises(AccessError):
            self.env['dist.assignment.history'].with_user(self.sup)._dist_record_assignment(self.d1, 'region', region=self.r2)

    def test_deactivate_and_reactivate(self):
        """SM-08-T03/T04, FR-DST-03 / FR-DST-04: user archived, every device token revoked (timestamp), state
        deactivated; reactivation sets a new initial password and state new."""
        with self.assertRaises(AccessError):
            self.d1.with_user(self.adm).action_deactivate()
        self.d1.with_user(self.adm_um).action_deactivate()
        self.assertEqual(self.d1.account_state, 'deactivated')
        self.assertFalse(self.d1.user_id.active)
        self.assertTrue(all(self.d1.device_ids.mapped('token_revoked_on')))
        with self.assertRaises(UserError):
            self.d1.with_user(self.adm_um).action_deactivate()
        action = self.d1.with_user(self.adm_um).action_reactivate()
        wiz = self.env['dist.distributor.account.wizard'].with_user(self.adm_um).with_context(action['context']).create(
            {'password': 'weakpass'})
        with self.assertRaises(UserError):
            wiz.action_reactivate()
        wiz.password = 'NewPass9'
        wiz.action_reactivate()
        self.assertFalse(wiz.password)
        self.assertEqual((self.d1.account_state, self.d1.password_changed), ('new', False))
        self.assertTrue(self.d1.user_id.active)

    def test_server_fields_protected(self):
        """account_state, password_changed, first_login_on, user_id are set by the system only."""
        for vals in ({'account_state': 'active'}, {'password_changed': True}, {'first_login_on': '2026-01-01'},
                     {'user_id': self.d2.user_id.id}):
            with self.assertRaises(UserError, msg=str(vals)):
                self.d3.with_user(self.adm).write(vals)
        with self.assertRaises(UserError):
            self.d1.with_user(self.adm).unlink()

    def test_archive_with_vehicle_refused(self):
        """Q-11: no staged action may leave a live assignment incoherent."""
        with self.assertRaises(UserError):
            self.d1.with_user(self.adm).action_archive()
