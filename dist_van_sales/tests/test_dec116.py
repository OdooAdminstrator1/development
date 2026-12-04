"""DEC-116 (SRS 1.17): D-19 timezone of open days, D-21 RR-04e prefix, D-22 report rules, D-23 map parameter, D-24
vehicle home-warehouse guards (FR-VEH-04), D-26 activity de-duplication (FR-NTF-05), D-27 blocked-device activity
(FR-DEV-03, SM-09-T04) and the SE-34 non-disclosure check."""
from datetime import datetime

from freezegun import freeze_time

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.models import check_method_name
from odoo.tests import new_test_user, tagged

from .test_step4 import Step4Common

SUP = 'dist_van_sales.group_dist_supervisor'


@tagged('post_install', '-at_install')
class TestVehicleReparentGuards(Step4Common):
    """FR-VEH-04 (a) + (b), DEC-116 D-24."""

    def _empty_van(self):
        """FIXTURE-ONLY: the van counted to zero (the O-5 case: sales not transferred, nothing on hand)."""
        Quant = self.env['stock.quant'].sudo()
        for product, qty in self.v1._dist_van_quantities().items():
            Quant._update_available_quantity(product, self.v1.location_id, -qty)
        self.v1.sudo()._dist_system().write({'distributor_id': False})

    def _change(self):
        self.v1.with_user(self.adm).write({'home_warehouse_id': self.wh2.id})

    def test_d24_unsent_sales_block_with_zero_stock(self):
        """(a): a not-posted day whose sales have no completed sold transfer blocks the change even with zero stock;
        nothing changes. Once the day is posted the change goes through and the location moves under WH2."""
        self._sale(3)
        self.day._dist_system().write({'state': 'pending'})       # FIXTURE-ONLY (no Open/Closing day left)
        self._empty_van()
        parent = self.v1.location_id.location_id
        with self.assertRaisesRegex(UserError, 'sales not yet transferred on distributor-day\\(s\\) %s' % self.day.name):
            self._change()
        self.assertEqual((self.v1.home_warehouse_id, self.v1.location_id.location_id), (self.wh1, parent))
        self.day._dist_system().write({'state': 'posted'})        # FIXTURE-ONLY
        self._change()
        self.assertEqual(self.v1.home_warehouse_id, self.wh2)
        self.assertEqual(self.v1.location_id.location_id, self.cfg2.vehicles_view_location_id)

    def test_d24_cancelled_sales_do_not_block(self):
        """(a) counts non-cancelled lines only: a day whose only sale is cancelled does not block."""
        self._cancel(self._sale(1))
        self.day._dist_system().write({'state': 'cleared'})       # FIXTURE-ONLY
        self._empty_van()
        self._change()
        self.assertEqual(self.v1.home_warehouse_id, self.wh2)

    def test_d24_open_transfer_blocks(self):
        """(b): a draft transfer to the van (and a loose move from it) blocks the change and is named; a done or
        cancelled one does not."""
        self.day._dist_system().write({'state': 'posted'})        # FIXTURE-ONLY
        self._empty_van()
        picking = self.env['stock.picking'].with_user(self.whk).create({
            'picking_type_id': self.wh1.int_type_id.id, 'location_id': self.wh1.lot_stock_id.id,
            'location_dest_id': self.v1.location_id.id,
            'move_ids': [(0, 0, {'name': 'to van', 'product_id': self.prod_a.id, 'product_uom_qty': 1,
                                 'product_uom': self.prod_a.uom_id.id, 'location_id': self.wh1.lot_stock_id.id,
                                 'location_dest_id': self.v1.location_id.id})]})
        with self.assertRaisesRegex(UserError, 'not done or cancelled \\(%s\\)' % picking.name):
            self._change()
        picking.with_user(self.whk).action_cancel()
        loose = self.env['stock.move'].create({'name': 'loose', 'product_id': self.prod_a.id, 'product_uom_qty': 1,
                                               'product_uom': self.prod_a.uom_id.id, 'location_id': self.v1.location_id.id,
                                               'location_dest_id': self.wh1.lot_stock_id.id})
        with self.assertRaisesRegex(UserError, 'not done or cancelled'):
            self._change()
        loose._action_cancel()
        self._change()
        self.assertEqual(self.v1.home_warehouse_id, self.wh2)

    def test_d24_van_moves_take_the_van_lock(self):
        """(b) under the lock: creating a transfer or a move from or to a van location, or moving one there, takes
        the versioned van lock (its revision increases); a transfer elsewhere does not."""
        def seq():
            self.v1.invalidate_recordset(['dist_lock_seq'])
            return self.v1.dist_lock_seq
        start = seq()
        Picking = self.env['stock.picking'].with_user(self.whk)
        to_van = Picking.create({'picking_type_id': self.wh1.int_type_id.id, 'location_id': self.wh1.lot_stock_id.id,
                                 'location_dest_id': self.v1.location_id.id})
        self.assertGreater(seq(), start)
        start = seq()
        elsewhere = Picking.create({'picking_type_id': self.wh1.int_type_id.id, 'location_id': self.wh1.lot_stock_id.id,
                                    'location_dest_id': self.wh1.lot_stock_id.id})
        self.assertEqual(seq(), start)
        elsewhere.write({'location_dest_id': self.v1.location_id.id})
        self.assertGreater(seq(), start)
        start = seq()
        self.env['stock.move'].create({'name': 'm', 'product_id': self.prod_a.id, 'product_uom_qty': 1, 'picking_id': to_van.id,
                                       'product_uom': self.prod_a.uom_id.id, 'location_id': self.wh1.lot_stock_id.id,
                                       'location_dest_id': self.v1.location_id.id})
        self.assertGreater(seq(), start)


@tagged('post_install', '-at_install')
class TestDec116Rules(Step4Common):
    """D-19, D-21, D-22, D-23, D-26, D-27 and SE-34."""

    def test_d19_open_days_in_company_calendar_timezone(self):
        """open_days counts in the company working calendar's timezone, whatever the reader's timezone: a close at
        22:30 UTC is the next day in Damascus (UTC+3) and the same day in UTC."""
        bd = self.bd
        calendar = self.c1.resource_calendar_id
        bd.sudo()._dist_system().write({'closed_on': datetime.combine(bd.date, datetime.min.time()).replace(hour=22, minute=30)})
        for company_tz, expected in (('Asia/Damascus', 2), ('UTC', 1)):
            calendar.sudo().tz = company_tz
            for reader_tz in ('America/Los_Angeles', 'Asia/Tokyo'):
                record = bd.with_user(self.sup).with_context(tz=reader_tz)
                record.invalidate_recordset(['open_days'])
                self.assertEqual(record.open_days, expected, (company_tz, reader_tz))

    def test_d21_prefix_never_widens(self):
        """RR-04e's has_group prefix narrows nothing away: every role X-02a/X-02b can scope implies group_dist_read,
        so a scoped user always gets the warehouse domain."""
        read = self.env.ref('dist_van_sales.group_dist_read')
        for xmlid in ('group_dist_keeper', 'group_dist_cashier', 'group_dist_supervisor'):
            group = self.env.ref('dist_van_sales.%s' % xmlid)
            self.assertIn(read, group.trans_implied_ids, xmlid)
        for user in (self.whk, self.csh, self.sup):
            self.assertTrue(user.dist_scoped_read and user.has_group('dist_van_sales.group_dist_read'), user.login)
            domain = self.env['ir.rule'].with_user(user)._compute_domain('sale.order', 'read')
            self.assertIn(('warehouse_id', 'in', user.dist_allowed_warehouse_ids.ids), list(domain), user.login)

    def test_d22_every_report_has_company_and_scope_rules(self):
        """RR-06a / RR-06b: each dist.report.* model has exactly a global company rule and a global scope rule, both
        read-only, and grants no write ACL."""
        models = [m for m in self.env.registry if m.startswith('dist.report.') and not self.env[m]._abstract]
        self.assertTrue(models)
        for model in models:
            rules = self.env['ir.rule'].sudo().search([('model_id.model', '=', model)])
            self.assertEqual(len(rules), 2, model)
            self.assertTrue(all(r['global'] and r.perm_read and not (r.perm_write or r.perm_create or r.perm_unlink)
                                for r in rules), model)
            domains = rules.mapped('domain_force')
            self.assertIn("[('company_id', 'in', company_ids)]", domains, model)
            self.assertTrue(any('dist_allowed_warehouse_ids' in d and 'dist_scoped_read' in d for d in domains), model)
            acl = self.env['ir.model.access'].sudo().search([('model_id.model', '=', model)])
            self.assertFalse(acl.filtered(lambda a: a.perm_write or a.perm_create or a.perm_unlink), model)

    def test_d23_map_reads_only_the_tile_parameter(self):
        """FR-SEC-05: a supervisor gets the tile URL through the map, but cannot read any parameter itself."""
        self.env['ir.config_parameter'].set_param('dist_van_sales.map_tile_url', '/tiles/{z}/{x}/{y}.png')
        self.assertEqual(self.env['dist.map'].with_user(self.sup)._dist_tile_url(), '/tiles/{z}/{x}/{y}.png')
        Param = self.env['ir.config_parameter'].with_user(self.sup)
        for key in ('dist_van_sales.map_tile_url', 'web.base.url', 'database.secret'):
            with self.assertRaises(AccessError, msg=key):
                Param.get_param(key)

    def test_d26_overdue_activity_once_per_day_done_included(self):
        """FR-NTF-05: the overdue cron run twice on one day, with the first activity marked done in between, creates
        no second activity: the Distribution type keeps done activities and they count."""
        self.assertTrue(self.env.ref('dist_van_sales.mail_act_distribution').keep_done)
        self.c1.dist_max_open_days = 1
        self.bd.sudo()._dist_system().write({'date': fields.Date.subtract(fields.Date.context_today(self.bd), days=3)})  # FIXTURE-ONLY
        BD = self.env['dist.business.day']
        first = BD._dist_cron_overdue_activities().filtered(lambda a: a.res_id == self.bd.id)
        self.assertTrue(first)
        first[0].action_feedback(feedback='seen')
        self.assertFalse(BD._dist_cron_overdue_activities().filtered(lambda a: a.res_id == self.bd.id))
        Activity = self.env['mail.activity'].with_context(active_test=False)
        self.assertEqual(Activity.search_count([('res_model', '=', 'dist.business.day'), ('res_id', '=', self.bd.id)]),
                         len(first))

    def _block(self, device, reason='Lost'):
        wiz = self.env['dist.device.block.wizard'].with_user(self.adm).create(
            {'device_ids': [(6, 0, device.ids)], 'reason': reason})
        return wiz.action_block()

    def _activities(self, device):
        return self.env['mail.activity'].with_context(active_test=False).search(
            [('res_model', '=', 'dist.device'), ('res_id', '=', device.id)])

    def test_d27_blocked_device_activity(self):
        """SM-09-T04 / FR-DEV-03: one activity per supervisor of the distributor's home warehouse (WH1), none for a
        WH2 supervisor; the note gives the last reported unsent count and when; a retried block is refused and
        creates nothing; Unblock and a new block create a new activity."""
        sup_wh2 = new_test_user(self.env, login='dist_sup_wh2_b', groups=SUP)
        sup_wh2.dist_allowed_warehouse_ids = [(6, 0, self.wh2.ids)]
        device = self.dev_a
        device._dist_system().write({'unsynced_count': 4, 'unsynced_reported_on': '2026-11-24 18:05:00'})  # FIXTURE-ONLY
        with freeze_time('2026-11-25 09:00:00'):
            self._block(device)
        acts = self._activities(device)
        recipients = acts.mapped('user_id')
        self.assertIn(self.sup, recipients)
        self.assertNotIn(sup_wh2, recipients)
        self.assertTrue(all(u.has_group(SUP) and self.wh1 in u.dist_allowed_warehouse_ids for u in recipients))
        self.assertEqual(len(acts), len(recipients))
        self.assertIn('4 unsent item(s) reported on 2026-11-24 18:05:00', acts[0].note)
        self.assertIn('Lost', acts[0].note)
        self.assertEqual(acts.mapped('activity_type_id'), self.env.ref('dist_van_sales.mail_act_distribution'))
        with self.assertRaisesRegex(UserError, 'already blocked'):
            self._block(device)
        self.assertEqual(self._activities(device), acts)
        acts.with_user(self.sup).filtered(lambda a: a.user_id == self.sup).action_feedback(feedback='called')
        device.with_user(self.adm).action_unblock()
        with freeze_time('2026-11-25 09:30:00'):
            self._block(device, 'Stolen')
        new = self._activities(device) - acts
        self.assertEqual(new.mapped('user_id'), recipients)
        self.assertIn('Stolen', new[0].note)

    def test_d27_no_count_reported_and_no_home_warehouse(self):
        """Without a reported count the note says so; a distributor without a vehicle (no home warehouse) gets the
        chatter note only."""
        device = self.dev_a
        self._block(device)
        self.assertIn('no unsent count reported', self._activities(device)[0].note)
        other = self.env['dist.device'].create({'distributor_id': self.d3.id, 'device_uid': 'UID-NOVAN'})
        other._dist_system().write({'state': 'approved'})        # FIXTURE-ONLY
        self.assertFalse(self.d3.home_warehouse_id)
        self._block(other)
        self.assertFalse(self._activities(other))
        self.assertIn('Blocked: Lost', other.message_ids[0].body)

    def test_se34_discloses_count_only(self):
        """SE-34: the refusal text is the count template only; neither the hidden pre-invoice nor the van (name,
        plate, id) reaches the caller; nothing is logged; the elevated helper is private (not callable by RPC)."""
        retailer = self.rt_ta
        retailer._dist_system().write({'region_id': self.d1.region_id.id})
        invoice = self._sale(1, retailer=retailer)
        sup_wh2 = new_test_user(self.env, login='dist_sup_wh2_c', groups=SUP)
        sup_wh2.dist_allowed_warehouse_ids = [(6, 0, self.wh2.ids)]
        messages = self.env['mail.message'].sudo().search_count([])
        action = retailer.with_user(sup_wh2).action_reject()
        wizard = self.env['dist.retailer.reject.wizard'].with_user(sup_wh2).with_context(**action['context']).create(
            {'mode': 'merge', 'target_id': self.rt1.id})
        with self.assertRaises(UserError) as cm:
            wizard.action_confirm()
        text = str(cm.exception)
        self.assertEqual(text, '1 pre-invoice(s) of this retailer are outside your access; nothing was merged. '
                               'Ask a Distribution Admin.')
        van = self.d1.vehicle_id
        for secret in (van.name, van.plate_number, invoice.name, self.d1.name):
            self.assertNotIn(secret, text)
        self.assertNotIn(str(van.id), text.replace('1 pre-invoice', ''))
        self.assertFalse([f for f, field in wizard._fields.items() if field.type == 'many2one'
                          and field.comodel_name in ('dist.vehicle', 'dist.pre.invoice')])
        self.assertEqual(self.env['mail.message'].sudo().search_count([]), messages)
        with self.assertRaises(AccessError):
            check_method_name('_dist_se34_scope')
