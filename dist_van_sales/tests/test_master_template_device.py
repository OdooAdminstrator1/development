from psycopg2 import IntegrityError

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged
from odoo.tools import mute_logger

from .common import DistMasterCommon


@tagged('post_install', '-at_install')
class TestTemplatesAndProducts(DistMasterCommon):
    """M-06, M-07, L-CST-M-06, FR-TPL-01…04, BR-49, X-04, INT-ODOO-08 (packaging), Q-12."""

    def test_template_by_keeper(self):
        """FR-TPL-01: WHK and ADM manage templates; SUP/AUD read only."""
        tpl = self.env['dist.load.template'].with_user(self.whk).create({'name': 'WHK tpl', 'line_ids': [
            (0, 0, {'product_id': self.prod_a.id, 'quantity': 3}),
            (0, 0, {'product_id': self.prod_b.id, 'quantity': 1})]})
        self.assertEqual(len(tpl.line_ids), 2)
        for user in (self.sup, self.aud):
            with self.assertRaises(AccessError, msg=user.login):
                tpl.with_user(user).name = 'x'
        with self.assertRaises(AccessError):
            self.env['dist.load.template'].with_user(self.csh).search([])

    def test_line_rules(self):
        """FR-TPL-02 / BR-49 / M-07: flagged storable products only, one line per product, quantity > 0,
        at least one line."""
        Tpl = self.env['dist.load.template'].with_user(self.adm)
        with self.assertRaises(ValidationError):
            Tpl.create({'name': 'Bad', 'line_ids': [(0, 0, {'product_id': self.prod_c.id, 'quantity': 1})]})
        with self.assertRaises(ValidationError):
            Tpl.create({'name': 'Zero', 'line_ids': [(0, 0, {'product_id': self.prod_a.id, 'quantity': 0})]})
        with self.assertRaises(ValidationError):
            Tpl.create({'name': 'Empty'})
        with mute_logger('odoo.sql_db'), self.assertRaises(IntegrityError), self.env.cr.savepoint():
            Tpl.create({'name': 'Dup', 'line_ids': [(0, 0, {'product_id': self.prod_a.id, 'quantity': 1}),
                                                     (0, 0, {'product_id': self.prod_a.id, 'quantity': 2})]})

    def test_packaging_conversion(self):
        """FR-TPL-03: 2 cartons of 24 → 48, recomputed on the server (also on write)."""
        line = self.tpl1.line_ids.filtered(lambda l: l.product_id == self.prod_b)
        self.assertEqual(line.quantity, 48)
        line.with_user(self.adm).write({'packaging_qty': 3, 'quantity': 1})
        self.assertEqual(line.quantity, 72)

    def test_product_flag(self):
        """X-04 / BR-49: a consumable product cannot be sold by distributors."""
        with self.assertRaises(ValidationError):
            self.env['product.product'].create({'name': 'Consumable', 'type': 'consu', 'dist_sold_by_distributors': True})
        with self.assertRaises(ValidationError):
            self.prod_a.product_tmpl_id.detailed_type = 'consu'

    def test_archive_default_template_refused(self):
        """Q-12: the default template of a vehicle cannot be archived; an unused one can."""
        with self.assertRaises(UserError):
            self.tpl1.with_user(self.adm).action_archive()
        spare = self.env['dist.load.template'].with_user(self.adm).create({'name': 'Spare', 'line_ids': [
            (0, 0, {'product_id': self.prod_a.id, 'quantity': 1})]})
        spare.with_user(self.adm).action_archive()

    def test_line_company_rule(self):
        """Q-12 / RR-01: lines carry the template's company; C2 lines are invisible to C1 users."""
        self.assertEqual(self.tpl_c2.line_ids.company_id, self.c2)
        self.assertFalse(self.env['dist.load.template.line'].with_user(self.adm).search([('template_id', '=', self.tpl_c2.id)]))


@tagged('post_install', '-at_install')
class TestDevices(DistMasterCommon):
    """M-08, FR-DEV-01…04, SM-09-T03/T04/T05, BR-46, FLD-06, L-ACT-19."""

    def test_approve_replaces_previous(self):
        """SM-09-T03 / FR-DEV-02 / BR-46: approving a pending device blocks the approved one ("Replaced",
        token revoked); exactly one approved device; no token issued."""
        self.dev_b.with_user(self.adm).action_approve()
        self.assertEqual(self.dev_a.state, 'blocked')
        self.assertEqual(self.dev_a.block_reason, 'Replaced')
        self.assertTrue(self.dev_a.token_revoked_on)
        self.assertEqual((self.dev_b.state, self.dev_b.approved_by_id), ('approved', self.adm))
        self.assertFalse(self.dev_b.token_issued_on)
        self.assertEqual(self.env['dist.device'].search_count([('distributor_id', '=', self.d1.id), ('state', '=', 'approved')]), 1)

    def test_one_approved_device_in_database(self):
        """BR-46 enforced by the database too."""
        with mute_logger('odoo.sql_db'), self.assertRaises(IntegrityError), self.env.cr.savepoint():
            self.dev_b.sudo()._dist_system().write({'state': 'approved'})
            self.env.flush_all()

    def test_block_and_unblock(self):
        """SM-09-T04/T05, FR-DEV-03/04: reason required, token revoked, chatter shows unsynced count;
        unblock only without another approved device."""
        wiz = self.env['dist.device.block.wizard'].with_user(self.adm).create({'device_ids': [(6, 0, self.dev_a.ids)], 'reason': 'Lost'})
        wiz.action_block()
        self.assertEqual((self.dev_a.state, self.dev_a.block_reason), ('blocked', 'Lost'))
        self.assertTrue(self.dev_a.token_revoked_on)
        self.assertIn('3', self.dev_a.message_ids[0].body)
        self.dev_b.with_user(self.adm).action_approve()
        with self.assertRaises(UserError):
            self.dev_a.with_user(self.adm).action_unblock()
        wiz = self.env['dist.device.block.wizard'].with_user(self.adm).create({'device_ids': [(6, 0, self.dev_b.ids)], 'reason': 'Stolen'})
        wiz.action_block()
        self.dev_a.with_user(self.adm).action_unblock()
        self.assertEqual(self.dev_a.state, 'approved')
        self.assertTrue(self.dev_a.token_revoked_on, 'no valid token until a new login')

    def test_rights(self):
        """L-ACT-19 / FR-SEC-02: only ADM runs device actions; protected fields; FLD-06."""
        for user in (self.sup, self.aud, self.erp_mgr):
            with self.assertRaises(AccessError, msg=user.login):
                self.dev_b.with_user(user).action_approve()
            with self.assertRaises(AccessError, msg=user.login):
                self.dev_a.with_user(user).action_open_block()
        with self.assertRaises(UserError):
            self.dev_a.with_user(self.adm).write({'state': 'blocked'})
        with self.assertRaises(AccessError):
            self.dev_a.with_user(self.adm).read(['token_hash'])
        with self.assertRaises(AccessError):
            self.env['dist.device'].with_user(self.adm).create({'distributor_id': self.d3.id, 'device_uid': 'X'})
        with self.assertRaises(UserError):
            self.dev_a.with_user(self.adm).unlink()

    def test_device_list_columns(self):
        """FR-DEV-01: list shows state, distributor, app version, last sync, unsynced count."""
        arch = self.env['dist.device'].get_view(view_type='tree')['arch']
        for name in ('state', 'distributor_id', 'app_version', 'last_sync_on', 'unsynced_count'):
            self.assertIn('name="%s"' % name, arch)


@tagged('post_install', '-at_install')
class TestInventoryAuthority(DistMasterCommon):
    """Q-02 (kept pending): standard inventory apply needs Inventory Administrator; ADM/WHK have
    Inventory User only, so the SRS handover count (FR-VEH-08) and van counts (Step 3) cannot use
    it with the approved roles. This test documents the discrepancy; no workaround is enabled."""

    def test_apply_inventory_needs_stock_manager(self):
        loc = self.v1.location_id
        quant = self.env['stock.quant'].sudo()._update_available_quantity(self.prod_a, loc, 5) or True
        quant = self.env['stock.quant'].sudo().search([('location_id', '=', loc.id), ('product_id', '=', self.prod_a.id)])
        for user in (self.adm, self.whk):
            self.assertFalse(user.has_group('stock.group_stock_manager'))
            q = quant.with_user(user).with_context(inventory_mode=True)
            q.inventory_quantity = 4
            with self.assertRaises(UserError, msg=user.login) as cm:
                q.action_apply_inventory()
            self.assertIn('Apply van count', str(cm.exception))  # assignment 17: one rule for van applies
