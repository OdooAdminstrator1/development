from odoo.exceptions import AccessError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from .common import DistMasterCommon, CSH, AUD


@tagged('post_install', '-at_install')
class TestMasterScoping(DistMasterCommon):
    """L-ACL-* (Step-2 models), RR-01, RR-02a/c/d/e, RR-04b, RR-04c, RR-05, RR-05r, DEC-101 D3/D4,
    FR-USR-02 (Step-2 models), FR-SEC-03 (DST data access)."""

    def see(self, user, model):
        return self.env[model].with_user(user).search([])

    def test_vehicle_and_distributor_warehouse_scope(self):
        """RR-04b / RR-04c: WHK, SUP, CSH of WH1 see V1 and its distributor D1 and D3 (no vehicle),
        not V2/D2; ADM/ACC/AUD see all of the company."""
        for user in (self.whk, self.sup, self.csh):
            self.assertEqual(self.see(user, 'dist.vehicle'), self.v1, user.login)
            self.assertEqual(self.see(user, 'dist.distributor'), self.d1 | self.d3, user.login)
        for user in (self.adm, self.acc, self.aud):
            self.assertEqual(self.see(user, 'dist.vehicle'), self.v1 | self.v2, user.login)
            self.assertEqual(self.see(user, 'dist.distributor'), self.d1 | self.d2 | self.d3, user.login)

    def test_combined_roles(self):
        """D4: SUP+AUD and WHK+AUD read all vehicles; writes stay on their warehouse."""
        for user in (self.sup_aud, self.whk_aud):
            self.assertEqual(self.see(user, 'dist.vehicle'), self.v1 | self.v2, user.login)
        self.v1.with_user(self.whk_aud).notes = 'own warehouse'
        with self.assertRaises(AccessError):
            self.v2.with_user(self.whk_aud).notes = 'other warehouse'

    def test_d3_cells(self):
        """D3: CSH and ACC have no access to history, templates and devices; adding AUD grants read."""
        for model in ('dist.assignment.history', 'dist.load.template', 'dist.device'):
            for user in (self.csh, self.acc):
                with self.assertRaises(AccessError, msg='%s %s' % (user.login, model)):
                    self.see(user, model)
        csh_aud = new_test_user(self.env, login='dist_csh_aud', groups=CSH + ',' + AUD)
        for model in ('dist.assignment.history', 'dist.load.template', 'dist.device'):
            self.assertTrue(self.see(csh_aud, model) is not None)

    def test_read_only_roles(self):
        """AUD, ACC: read only on master data."""
        for user in (self.aud, self.acc):
            for rec in (self.r1, self.rt1, self.d1, self.v1):
                with self.assertRaises(AccessError, msg='%s %s' % (user.login, rec._name)):
                    rec.with_user(user).write({'name': 'x'} if rec._name != 'dist.distributor' else {'phone': 'x'})

    def test_company_isolation(self):
        """RR-01: C2 master data invisible to C1 users."""
        for model, rec in (('dist.region', self.r_c2), ('dist.load.template', self.tpl_c2)):
            self.assertNotIn(rec, self.see(self.adm, model))
            self.assertIn(rec, self.env[model].with_user(self.adm_c1c2).with_context(
                allowed_company_ids=[self.c1.id, self.c2.id]).search([]))

    def test_distributor_portal_access(self):
        """RR-02a/c/d/e: a distributor reads its own record, vehicle, devices and region only; no writes;
        cash reasons none, cancel reasons read."""
        dst1 = self.d1.user_id
        self.assertEqual(self.see(dst1, 'dist.distributor'), self.d1)
        self.assertEqual(self.see(dst1, 'dist.vehicle'), self.v1)
        self.assertEqual(self.see(dst1, 'dist.device'), self.dev_a | self.dev_b)
        self.assertEqual(self.see(dst1, 'dist.region'), self.r1)
        self.see(dst1, 'dist.cancel.reason')
        with self.assertRaises(AccessError):
            self.see(dst1, 'dist.cash.reason')
        for rec, vals in ((self.d1, {'phone': '1'}), (self.v1, {'notes': 'x'}), (self.dev_a, {'model': 'x'})):
            with self.assertRaises(AccessError, msg=rec._name):
                rec.with_user(dst1).write(vals)
        with self.assertRaises(AccessError):
            self.env['dist.assignment.history'].with_user(dst1).search([])
