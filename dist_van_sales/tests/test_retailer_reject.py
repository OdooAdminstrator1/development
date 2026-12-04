"""Retailer open balance (FR-RET-09, M-02), W-05 reject with Deactivate (FR-RET-06, SM-07-T05, BR-25), and evidence for
built behaviour without a test so far (L-SM04-C1/C2, L-CST-M-12/14/15, BR-04, L-ACT-08 refusals)."""
import psycopg2

from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged
from odoo.tools import mute_logger

from .test_step4 import Step4Common


@tagged('post_install', '-at_install')
class TestRetailerBalanceAndReject(Step4Common):

    def test_open_balance_and_filter(self):
        """FR-RET-09 / M-02: open balance = Σ due of non-cancelled pre-invoices; "With open balance" filter; the
        balance and the pre-invoice list are not readable by a distributor."""
        a = self._sale(2)
        b = self._sale(1)
        self._cancel(b)
        self.assertEqual(self.rt1.open_balance, a.amount_due)
        self._collect(a, self.price_a)
        self.assertEqual(self.rt1.open_balance, a.amount_due)
        Retailer = self.env['dist.retailer'].with_user(self.sup)
        self.assertIn(self.rt1, Retailer.search([('open_balance', '>', 0)]))
        self.assertNotIn(self.rt_r2, Retailer.search([('open_balance', '>', 0)]))
        distributor = self.d1.user_id
        self.assertNotIn('open_balance', self.env['dist.retailer'].with_user(distributor).fields_get())
        with self.assertRaises(AccessError):
            self.rt1.with_user(distributor).read(['open_balance'])

    def test_reject_deactivate(self):
        """SM-07-T05 / BR-25: SUP rejects a to-approve retailer with Deactivate; it is archived and rejected; its
        pre-invoices and balance stay and remain collectable."""
        retailer = self.rt_ta
        self.rt_ta._dist_system().write({'region_id': self.d1.region_id.id})
        inv = self._sale(2, retailer=retailer)
        balance = retailer.open_balance
        action = retailer.with_user(self.sup).action_reject()
        Wizard = self.env['dist.retailer.reject.wizard'].with_user(self.sup).with_context(**action['context'])
        Wizard.create({'mode': 'deactivate', 'note': 'duplicate shop'}).action_confirm()
        retailer.invalidate_recordset()
        self.assertEqual((retailer.approval_state, retailer.active), ('rejected', False))
        self.assertEqual((inv.retailer_id, inv.state, retailer.open_balance), (retailer, 'synced', balance))
        self._collect(inv, self.price_a)                                  # still collectable
        self.assertEqual(retailer.open_balance, balance - self.price_a)
        with self.assertRaisesRegex(UserError, r'Only a retailer waiting for approval can be rejected \(.* is Rejected\)'):
            retailer.with_user(self.sup).action_reject()

    # ------------------------------------------------------------------ W-05 Merge (FR-RET-07, DEC-115)
    def _merge(self, retailer, target, user=None, **vals):
        action = retailer.with_user(user or self.sup).action_reject()
        wizard = self.env['dist.retailer.reject.wizard'].with_user(user or self.sup).with_context(**action['context']).create(
            dict({'mode': 'merge', 'target_id': target.id}, **vals))
        return wizard.action_confirm()

    def test_merge_open_and_closed_days(self):
        """FR-RET-07 / SM-07-T04 / BR-25 / FR-BD-05 exception (DEC-115, option A): every pre-invoice of the rejected
        retailer moves to the target, also on a closed Business Day; only retailer_id changes; collections follow;
        the target balance grows by the moved balance; chatter on both retailers and each pre-invoice."""
        retailer = self.rt_ta
        retailer._dist_system().write({'region_id': self.d1.region_id.id})
        paid = self._sale(2, retailer=retailer, paid=self.price_a)
        open_inv = self._sale(1, retailer=retailer)
        collection = self._collect(open_inv, self.price_a / 2)
        cancelled = self._sale(1, retailer=retailer)
        self._cancel(cancelled)
        self.bd._dist_system().write({'state': 'closed'})                 # FIXTURE-ONLY: the sales' BD is closed
        invoices = paid | open_inv | cancelled
        before = {i.id: (i.amount_total, i.amount_paid_at_sale, i.amount_due, i.state, i.region_id, i.business_day_id,
                         i.distributor_id, i.name) for i in invoices}
        moved_balance, target_balance = retailer.open_balance, self.rt1.open_balance
        self._merge(retailer, self.rt1)
        self.env.invalidate_all()
        self.assertEqual(set(invoices.mapped('retailer_id')), {self.rt1})
        self.assertEqual({i.id: (i.amount_total, i.amount_paid_at_sale, i.amount_due, i.state, i.region_id,
                                 i.business_day_id, i.distributor_id, i.name) for i in invoices}, before)
        self.assertEqual((collection.retailer_id, collection.pre_invoice_id, collection.amount), (self.rt1, open_inv, self.price_a / 2))
        self.assertEqual((retailer.approval_state, retailer.active, retailer.merged_into_id), ('rejected', False, self.rt1))
        self.assertFalse(self.env['dist.pre.invoice'].with_context(active_test=False).search([('retailer_id', '=', retailer.id)]))
        self.assertEqual((retailer.open_balance, self.bd.state), (0.0, 'closed'))
        self.assertAlmostEqual(self.rt1.open_balance, target_balance + moved_balance, places=2)
        for record in (retailer, self.rt1) + tuple(invoices):
            self.assertTrue(record.message_ids.filtered(lambda m: 'merge' in (m.body or '').lower()), record.display_name)

    def test_merge_refused_outside_scope(self):
        """DEC-115: a supervisor who cannot write every affected pre-invoice is refused; the message gives only the
        count, nothing moves. Merge also refuses an invalid target."""
        retailer = self.rt_ta
        retailer._dist_system().write({'region_id': self.d1.region_id.id})
        invoice = self._sale(1, retailer=retailer)
        sup_wh2 = new_test_user(self.env, login='dist_sup_wh2', groups='dist_van_sales.group_dist_supervisor')
        sup_wh2.dist_allowed_warehouse_ids = [(6, 0, self.wh2.ids)]
        with self.assertRaisesRegex(UserError, r'^1 pre-invoice\(s\) of this retailer are outside your access; nothing was merged'):
            self._merge(retailer, self.rt1, user=sup_wh2)
        self.env.invalidate_all()
        self.assertEqual((invoice.retailer_id, retailer.approval_state, retailer.active), (retailer, 'to_approve', True))
        other = self.env['dist.retailer'].with_user(self.sup).create({'name': 'Off', 'shop_name': 'Off', 'phone': '0911777888',
                                                                      'region_id': self.r1.id})
        other.write({'active': False})
        for target in (other,):
            with self.assertRaisesRegex(UserError, 'another approved, active retailer'):
                self._merge(retailer, target)
        self._merge(retailer, self.rt1)                                   # the scoped supervisor of WH1 can
        self.assertEqual(invoice.retailer_id, self.rt1)

    def test_merge_cross_region_needs_confirmation(self):
        """DEC-115 A1: a target in another region needs the explicit confirmation that the proposing distributor may
        lose mobile access to the moved debts."""
        retailer = self.rt_ta
        retailer._dist_system().write({'region_id': self.d1.region_id.id})
        invoice = self._sale(1, retailer=retailer)
        with self.assertRaisesRegex(UserError, 'may lose mobile access'):
            self._merge(retailer, self.rt_r2)
        self.assertEqual(invoice.retailer_id, retailer)
        self._merge(retailer, self.rt_r2, confirm_cross_region=True)
        self.assertEqual((invoice.retailer_id, invoice.region_id), (self.rt_r2, self.d1.region_id))   # snapshot kept

    def test_reject_roles(self):
        """L-ACT-16 / §8.5: only SUP and ADM reject; the wizard refuses other callers on the server."""
        for user in (self.whk, self.csh, self.acc, self.aud):
            with self.assertRaises(AccessError, msg=user.login):
                self.rt_ta.with_user(user).action_reject()
            with self.assertRaises(AccessError, msg=user.login):
                self.env['dist.retailer.reject.wizard'].with_user(user).create({'retailer_id': self.rt_ta.id})
        self.rt_ta.with_user(self.adm).action_reject()

    # ------------------------------------------------------------------ evidence for built behaviour
    def test_payment_states(self):
        """L-SM04-C1/C2/C3: not paid, partial, paid."""
        inv = self._sale(2)
        self.assertEqual(inv.payment_state, 'not_paid')
        self._collect(inv, self.price_a)
        self.assertEqual(inv.payment_state, 'partial')
        self._collect(inv, inv.amount_due)
        self.assertEqual((inv.amount_due, inv.payment_state), (0.0, 'paid'))

    def test_sql_constraints(self):
        """L-CST-M-12 (one BD per company and date), L-CST-M-14 (one snapshot line per product), L-CST-M-15 (unique
        client UUID, paid at sale ≥ 0), hit directly in the database."""
        inv = self._sale(1)
        line = self.day.line_ids[:1]
        cr = self.env.cr

        def duplicate(table, row_id):
            """INSERT a copy of a row (all columns except id), so that only the unique constraint can fail."""
            cr.execute("SELECT column_name FROM information_schema.columns WHERE table_name = %s AND column_name != 'id'", [table])
            cols = ', '.join('"%s"' % r[0] for r in cr.fetchall())
            return ('INSERT INTO %s (%s) SELECT %s FROM %s WHERE id = %%s' % (table, cols, cols, table), [row_id])
        statements = [
            duplicate('dist_business_day', self.bd.id),
            duplicate('dist_distributor_day_line', line.id),
            ('UPDATE dist_pre_invoice SET client_uuid = (SELECT client_uuid FROM dist_pre_invoice WHERE id = %s) '
             'WHERE id = (SELECT MAX(id) FROM dist_pre_invoice WHERE id != %s)', [inv.id, inv.id]),
            ('UPDATE dist_pre_invoice SET amount_paid_at_sale = -1 WHERE id = %s', [inv.id]),
        ]
        self._sale(1)
        self.env.flush_all()
        for (sql, params), code in zip(statements, ('23505', '23505', '23505', '23514')):   # unique / check violation
            with self.subTest(sql=sql[:40]), mute_logger('odoo.sql_db'):
                with self.assertRaises(psycopg2.IntegrityError) as err, self.env.cr.savepoint():
                    self.env.cr.execute(sql, params)
                self.assertEqual(err.exception.pgcode, code)

    def test_br04_newer_business_day(self):
        """BR-04: with a distributor-day of BD1 not closed, BD2 opens and the same distributor gets a day in BD2 and
        sells in it (FIXTURE-ONLY: BD1 moved to yesterday so that today's BD can open)."""
        self._sale(1)
        self.day.with_user(self.whk).action_start_closing()
        self.env.cr.execute('UPDATE dist_business_day SET date = date - 1 WHERE id = %s', [self.bd.id])
        self.env.invalidate_all()
        bd2 = self.env['dist.business.day'].browse(self.env['dist.business.day'].with_user(self.sup).action_open_today()['res_id'])
        day2 = self.env['dist.distributor.day'].with_user(self.sup).create({'business_day_id': bd2.id, 'distributor_id': self.d1.id})
        self.env['stock.quant']._update_available_quantity(self.prod_a, self.v1.location_id, 2)
        inv2 = self._sale(1, day=day2)
        self.assertEqual((self.day.state, day2.state, inv2.business_day_id), ('closing', 'open', bd2))

    def test_report_damaged_refused_for_other_roles(self):
        """L-ACT-08: Report damaged/lost is refused for CSH, ACC, AUD and the distributor."""
        self.day.with_user(self.whk).action_start_closing()
        for user in (self.csh, self.acc, self.aud, self.d1.user_id):
            with self.assertRaises(AccessError, msg=user.login):
                self.day.with_user(user).action_report_damaged()
