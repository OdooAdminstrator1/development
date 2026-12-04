from odoo.exceptions import AccessError
from odoo.tests import tagged

from .common import DistCommon

M11 = 'dist.warehouse.config'


@tagged('post_install', '-at_install')
class TestSecurityScoping(DistCommon):
    """FR-USR-01, FR-USR-02 (M-11 part), X-02, X-02a, X-02b, RR-01, RR-04d, RR-05, RR-05r,
    L-ACL-dist.warehouse.config, DEC-101 D3/D4, ISSUE-34."""

    def visible(self, user, company_ids=None):
        env = self.env(user=user, context={'allowed_company_ids': company_ids or user.company_ids.ids})
        return env[M11].search([])

    def test_scoped_roles_read_own_warehouse_only(self):
        """FR-USR-02 / RR-04d: WHK, SUP (WH1) see only the WH1 configuration."""
        for user in (self.whk, self.sup):
            self.assertEqual(self.visible(user), self.cfg1, user.login)
            with self.assertRaises(AccessError):
                self.cfg2.with_user(user).read(['warehouse_id'])

    def test_scoped_roles_cannot_write(self):
        """L-ACL-dist.warehouse.config: SUP/WHK read only."""
        for user in (self.whk, self.sup):
            with self.assertRaises(AccessError):
                self.cfg1.with_user(user).write({'active': False})
            with self.assertRaises(AccessError):
                self.env[M11].with_user(user).create({'warehouse_id': self.wh2.id})
            with self.assertRaises(AccessError):
                self.cfg1.with_user(user).unlink()

    def test_cashier_has_no_access(self):
        """DEC-101 D3 (A-03): the CSH cell is "—": no access to M-11."""
        with self.assertRaises(AccessError):
            self.env[M11].with_user(self.csh).search([])

    def test_unscoped_roles_read_all_of_their_companies(self):
        """RR-05 (ADM, ACC), RR-05r (AUD), RR-01: all C1 configurations, never C2."""
        for user in (self.adm, self.acc, self.aud):
            self.assertEqual(self.visible(user), self.cfg1 | self.cfg2, user.login)

    def test_auditor_reads_but_never_writes(self):
        """DEC-101 D4: AUD widens reading only."""
        with self.assertRaises(AccessError):
            self.cfg1.with_user(self.aud).write({'active': False})

    def test_combined_scoped_plus_auditor(self):
        """DEC-101 D4: SUP+AUD / WHK+AUD read all warehouses; write scope stays own warehouse.

        Step 1 has no M-11 write ACL for SUP/WHK, so the write scope is proven at the rule
        level: the write domain of the combined user is the RR-04d domain only.
        """
        Rule = self.env['ir.rule']
        for user in (self.sup_aud, self.whk_aud):
            self.assertEqual(self.visible(user), self.cfg1 | self.cfg2, user.login)
            read_dom = Rule.with_user(user)._compute_domain(M11, 'read')
            write_dom = Rule.with_user(user)._compute_domain(M11, 'write')
            config = self.env[M11].with_context(active_test=False)
            self.assertEqual(config.search(read_dom), self.cfg1 | self.cfg2)  # RR-01 keeps C2 out
            self.assertEqual(config.search(write_dom), self.cfg1, user.login)

    def test_admin_writes_all_warehouses(self):
        """RR-05 + ACL: ADM edits any configuration of its companies."""
        self.cfg2.with_user(self.adm).write({'active': False})
        self.assertFalse(self.cfg2.active)

    def test_company_isolation(self):
        """RR-01: C2 configuration invisible to C1 users; visible when C2 is active."""
        self.assertNotIn(self.cfg3, self.visible(self.adm_c1c2, [self.c1.id]))
        self.assertIn(self.cfg3, self.visible(self.adm_c1c2, [self.c1.id, self.c2.id]))
        with self.assertRaises(AccessError):
            self.cfg3.with_user(self.adm).read(['warehouse_id'])

    def test_scope_flags(self):
        """X-02a / X-02b (DEC-101 D4): read/write scope flags per role combination."""
        expected = {
            self.whk: (True, True), self.csh: (True, True), self.sup: (True, True),
            self.sup_aud: (False, True), self.whk_aud: (False, True), self.aud: (False, False),
            self.acc: (False, False), self.adm: (False, False), self.sales: (False, False),
            self.dst: (False, False),
        }
        for user, (scoped_read, scoped_write) in expected.items():
            self.assertEqual((user.dist_scoped_read, user.dist_scoped_write), (scoped_read, scoped_write), user.login)

    def test_allowed_warehouses_edit_rights(self):
        """FR-USR-01: ADM (with the standard Access Rights group needed to edit users) sets the
        field; Access Rights without ADM, ADM without Access Rights, and the user itself are refused."""
        self.whk.with_user(self.adm_um).write({'dist_allowed_warehouse_ids': [(6, 0, (self.wh1 | self.wh2).ids)]})
        self.assertEqual(self.whk.dist_allowed_warehouse_ids, self.wh1 | self.wh2)
        for user in (self.erp_mgr, self.adm, self.whk):
            with self.assertRaises(AccessError, msg=user.login):
                self.whk.with_user(user).write({'dist_allowed_warehouse_ids': [(6, 0, self.wh1.ids)]})
        self.sup.with_user(self.sysadmin).write({'dist_allowed_warehouse_ids': [(6, 0, self.wh2.ids)]})
        self.assertEqual(self.sup.dist_allowed_warehouse_ids, self.wh2)

    def test_scope_change_effective_immediately(self):
        """ISSUE-34 / FR-USR-02: a new allowed set applies at once (rule cache cleared)."""
        self.assertEqual(self.visible(self.whk), self.cfg1)
        self.whk.with_user(self.adm_um).write({'dist_allowed_warehouse_ids': [(6, 0, (self.wh1 | self.wh2).ids)]})
        self.assertEqual(self.visible(self.whk), self.cfg1 | self.cfg2)
        self.whk.with_user(self.adm_um).write({'dist_allowed_warehouse_ids': [(5, 0, 0)]})
        self.assertFalse(self.visible(self.whk))

    def test_menus_by_role(self):
        """L-MENU (§9.1): Configuration menus for ADM only; SUP does not see the settings screen."""
        Menu = self.env['ir.ui.menu']
        settings = self.env.ref('dist_van_sales.menu_dist_settings')
        warehouses = self.env.ref('dist_van_sales.menu_dist_warehouse_config')
        adm_menus = Menu.with_user(self.adm)._visible_menu_ids()
        self.assertIn(settings.id, adm_menus)
        self.assertIn(warehouses.id, adm_menus)
        for user in (self.sup, self.whk, self.acc, self.aud):
            self.assertNotIn(settings.id, Menu.with_user(user)._visible_menu_ids(), user.login)
