"""Step 5 (assignment 19, DEC-109): cash fields, SDD-04 state derivation, W-03, distribution payment
guards and the SE-19 / SE-20 payment effects, plus the sold-transfer edge cases carried into this pass.

Posting is released behind ``DIST_PAYMENT_POSTING_ENABLED`` (off in this build). Part B tests patch the
switch on inside the test; ``TestPaymentGate`` proves the shipped state."""
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form, tagged
from odoo.tests.common import new_test_user

from odoo.addons.dist_van_sales.models import account_payment as payment_module
from odoo.addons.dist_van_sales.models.dist_common import _SYSTEM_TOKEN
from odoo.addons.dist_van_sales.models.dist_distributor_day import dist_derive_state
from .common import CSH, SUP
from .test_step4 import Step4Common

ENABLED = patch.object(payment_module, 'DIST_PAYMENT_POSTING_ENABLED', True)


class Step5Common(Step4Common):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.journal = env['account.journal'].create({'name': 'Dist cash', 'type': 'cash', 'code': 'DCSH',
                                                     'company_id': cls.c1.id})
        cls.c1.dist_cash_journal_id = cls.journal
        cls.shortage = env['dist.cash.reason'].create({'name': 'Shortage', 'code': 'SHORT'})
        cls.credit_reason = env['dist.cash.reason'].search([('is_system', '=', True)], limit=1)
        cls.csh2 = new_test_user(env, login='dist_csh2', groups=CSH, company_id=cls.c1.id, company_ids=[(6, 0, cls.c1.ids)])
        cls.csh2.dist_allowed_warehouse_ids = [(6, 0, cls.wh2.ids)]
        cls.sup2 = new_test_user(env, login='dist_sup2', groups=SUP, company_id=cls.c1.id, company_ids=[(6, 0, cls.c1.ids)])
        cls.sup2.dist_allowed_warehouse_ids = [(6, 0, cls.wh2.ids)]

    # ------------------------------------------------------------------ helpers
    def _close_day(self, day=None):
        day = day or self.day
        day.with_user(self.whk).action_start_closing()
        sold = self._sold(day)
        if sold:
            self._validate(sold)
        return day

    def _stock_done(self, day=None):
        (day or self.day).with_user(self.whk).action_stock_done()

    def _payment(self, kind='day_handover', amount=None, user=None, day=None, collections=None, button=True):
        """As the payment form does: the button's context defaults through default_get, then the user's values
        (standard ``account.payment.create`` ignores a context default journal outside the form)."""
        day = day or self.day
        user = user or self.csh
        if button:
            action = (day.with_user(user).action_register_handover() if kind == 'day_handover'
                      else day.with_user(user).action_register_collections())
            context = action['context']
        else:
            context = day._dist_payment_defaults(kind)
        Payment = self.env['account.payment'].with_user(user).with_context(**context)
        vals = Payment.default_get(['journal_id', 'amount', 'dist_collection_ids'])
        if amount is not None:
            vals['amount'] = amount
        if collections is not None:
            vals['dist_collection_ids'] = [(6, 0, collections.ids)]
        return Payment.create(vals)

    def _activities(self, day=None):
        day = day or self.day
        return self.env['mail.activity'].search([('res_model', '=', 'dist.distributor.day'), ('res_id', '=', day.id),
                                                 ('activity_type_id', '=', self.env.ref('dist_van_sales.mail_act_dist_cash_difference').id)])


@tagged('post_install', '-at_install')
class TestStateDerivation(Step5Common):
    """TS-03 (SDD-04, L-SM02-R1…R3), FR-DDY-09, SM-02-T04/T08, BR-35."""

    def test_ts03_matrix(self):
        cur = self.syp
        rows = [  # stock_done, cash_confirmed, unexplained, approved==unexplained, expected
            (False, False, 0, False, 'closing'), (True, False, 0, False, 'closing'),
            (False, True, 0, False, 'closing'), (True, True, 0, False, 'cleared'),
            (False, True, 500, False, 'pending'), (True, True, 500, False, 'pending'),
            (False, True, 500, True, 'closing'), (True, True, 500, True, 'cleared')]
        for start in ('closing', 'pending', 'cleared'):
            for stock_done, confirmed, gap, approved, expected in rows:
                self.assertEqual(dist_derive_state(start, stock_done, confirmed, gap, approved, cur), expected,
                                 (start, stock_done, confirmed, gap, approved))
        for state in ('open', 'posted'):
            self.assertEqual(dist_derive_state(state, True, True, 500, False, cur), state)

    def test_zero_sales_day(self):
        """TS-03 plus: no pre-invoices → Closing, Stock done → Cleared without payment, Reopen → Closing."""
        self.day.with_user(self.whk).action_start_closing()
        self.assertEqual((self.day.state, self.day.cash_confirmed, self.day.amount_unexplained), ('closing', True, 0.0))
        self._stock_done()
        self.assertEqual(self.day.state, 'cleared')
        self.day.with_user(self.whk).action_reopen_stock()
        self.assertEqual(self.day.state, 'closing')

    def test_cash_fields_and_credit_day(self):
        """FR-CSH-04, BR-27 / BR-28: expected, paid at sale and retailer credit; cancelled sales excluded. A day
        whose sales are all on credit is cash-confirmed without a payment and clears after Stock done."""
        a = self._sale(2, paid=0.0)
        b = self._sale(1, paid=0.0)
        self._cancel(b)
        self.assertEqual(self.day.amount_expected, a.amount_total)
        self.assertEqual((self.day.amount_paid_at_sale, self.day.amount_retailer_credit), (0.0, a.amount_total))
        self.assertFalse(self.day.cash_confirmed)                    # still Open
        self._close_day()
        self.assertTrue(self.day.cash_confirmed)
        self._stock_done()
        self.assertEqual(self.day.state, 'cleared')

    def test_paid_day_waits_for_cash(self):
        """A day with cash paid at sale is not cash-confirmed without a posted handover: Stock done leaves it Closing."""
        inv = self._sale(2, paid=self.price_a)
        self._close_day()
        self._stock_done()
        self.assertEqual((self.day.state, self.day.cash_confirmed, self.day.amount_paid_at_sale), ('closing', False, inv.amount_paid_at_sale))

    def test_w04_on_cleared_day(self):
        """SM-03-T05 + SDD-11 + SM-02-T08: W-04 on a Cleared day whose sold transfer is done creates the draft
        sold_reverse, resets Stock done and returns the day to Closing."""
        inv = self._sale(1)
        self._sale(1)
        self._close_day()
        self._stock_done()
        self.assertEqual(self.day.state, 'cleared')
        self._cancel(inv)
        reverse = self.day.picking_ids.filtered(lambda p: p.dist_transfer_kind == 'sold_reverse')
        self.assertEqual((reverse.state, self.day.stock_done, self.day.state), ('draft', False, 'closing'))

    def test_upgrade_recompute(self):
        """Q-S5-11: the install/upgrade hook re-derives a stale state from stored facts only (FIXTURE-ONLY
        stale state)."""
        self._close_day()
        self._stock_done()
        self.day._dist_system().write({'state': 'closing'})
        self.env['dist.distributor.day'].sudo()._dist_upgrade_recompute()
        self.assertEqual(self.day.state, 'cleared')
        self.assertFalse(self._activities())


@tagged('post_install', '-at_install')
class TestPaymentGuards(Step5Common):
    """SM-10-G1, BR-44, BR-30 (payment), FLD-04, RR-04f, FR-CSH-01, L-ACT-11/12, FR-SEC-02, Q-S5-04."""

    def test_g1_values(self):
        """X-16 / X-17 / X-18."""
        Payment = self.env['account.payment'].with_user(self.csh)
        base = {'payment_type': 'inbound', 'partner_type': 'customer', 'partner_id': self.customer.id,
                'amount': 10.0, 'journal_id': self.journal.id, 'currency_id': self.syp.id}
        with self.assertRaisesRegex(ValidationError, 'need a kind, a distributor and a Business Day'):
            Payment.create(base)
        with self.assertRaisesRegex(ValidationError, 'need a kind'):
            Payment.create(dict(base, dist_payment_kind='day_handover', dist_distributor_id=self.d1.id))
        usd = self.env.ref('base.USD')
        with self.assertRaisesRegex(ValidationError, 'pricelist currency'):
            Payment.create(dict(base, currency_id=usd.id, dist_payment_kind='day_handover', dist_distributor_id=self.d1.id,
                                dist_business_day_id=self.bd.id))
        other = self.env['res.partner'].create({'name': 'Walk-in'})
        with self.assertRaisesRegex(ValidationError, 'inbound payment of the Distribution Customer'):
            Payment.create(dict(base, partner_id=other.id, dist_payment_kind='day_handover', dist_distributor_id=self.d1.id,
                                dist_business_day_id=self.bd.id))
        ordinary = Payment.create(dict(base, partner_id=other.id))
        self.assertFalse(ordinary.dist_payment_kind)
        pay = Payment.create(dict(base, dist_payment_kind='day_handover', dist_distributor_id=self.d1.id,
                                  dist_business_day_id=self.bd.id))
        self.assertEqual((pay.dist_distributor_day_id, pay.dist_warehouse_id), (self.day, self.wh1))      # X-19, X-20

    def test_register_payment_wizard_refused_for_distribution_customer(self):
        """SDD-19: the standard Register Payment of a Distribution Customer invoice is refused by G1; for any
        other customer it works, reconciles, and resets and cancels as standard (L-DOD-4)."""
        def invoice(partner):
            move = self.env['account.move'].with_user(self.csh).create({
                'move_type': 'out_invoice', 'partner_id': partner.id,
                'invoice_line_ids': [(0, 0, {'name': 'x', 'quantity': 1, 'price_unit': 100.0, 'tax_ids': [(6, 0, [])]})]})
            move.action_post()
            return move
        def register(move):
            return self.env['account.payment.register'].with_user(self.csh).with_context(
                active_model='account.move', active_ids=move.ids).create({'journal_id': self.journal.id})._create_payments()
        with self.assertRaisesRegex(ValidationError, 'need a kind'):
            register(invoice(self.customer))
        normal = invoice(self.env['res.partner'].create({'name': 'Normal customer'}))
        payment = register(normal)
        self.assertEqual((payment.state, normal.payment_state in ('paid', 'in_payment')), ('posted', True))
        payment.with_user(self.csh).action_draft()
        self.assertEqual((payment.state, normal.payment_state), ('draft', 'not_paid'))
        payment.with_user(self.csh).action_post()
        payment.with_user(self.csh).action_cancel()
        self.assertEqual(payment.state, 'cancel')

    def test_register_handover_button(self):
        """FR-CSH-01: CSH/ACC only, Closing/Pending only; defaults per FR-CSH-01 and SET-G-07."""
        for user in (self.whk, self.sup, self.adm):
            with self.assertRaises(AccessError):
                self.day.with_user(user).action_register_handover()
        with self.assertRaisesRegex(UserError, 'Closing or Pending'):
            self.day.with_user(self.csh).action_register_handover()
        self._close_day()
        pay = self._payment(amount=0.0, user=self.acc)
        self.assertEqual((pay.partner_id, pay.payment_type, pay.dist_payment_kind, pay.dist_distributor_id, pay.dist_business_day_id,
                          pay.currency_id, pay.journal_id, pay.state),
                         (self.customer, 'inbound', 'day_handover', self.d1, self.bd, self.syp, self.journal, 'draft'))
        with self.assertRaises(AccessError):                         # RR-04a: a WH2 cashier cannot read the day
            self.day.with_user(self.csh2).action_register_handover()

    def test_rr04f_scope(self):
        """RR-04f-r/w: a WH2 cashier neither sees nor edits a WH1 distribution payment; ordinary payments stay visible."""
        self._close_day()
        pay = self._payment()
        ordinary = self.env['account.payment'].with_user(self.csh).create({
            'payment_type': 'inbound', 'partner_type': 'customer', 'amount': 5.0, 'journal_id': self.journal.id,
            'partner_id': self.env['res.partner'].create({'name': 'Other'}).id})
        visible = self.env['account.payment'].with_user(self.csh2).search([('id', 'in', (pay | ordinary).ids)])
        self.assertEqual(visible, ordinary)
        with self.assertRaises(AccessError):
            pay.with_user(self.csh2).write({'memo': 'x'} if 'memo' in pay._fields else {'ref': 'x'})
        self.assertEqual(self.env['account.payment'].with_user(self.acc).search([('id', '=', pay.id)]), pay)

    def test_actor_and_move_level_guards(self):
        """SM-10 actors (CSH/ACC only), Q-S5-04 (the journal entry follows the payment buttons only) and
        FLD-04 (distribution fields only in draft)."""
        self._close_day()
        pay = self._payment()
        for user in (self.sup, self.adm, self.whk):
            with self.assertRaises(AccessError):
                pay.with_user(user).action_cancel()
        with self.assertRaisesRegex(UserError, 'Use the buttons of the distribution payment'):
            pay.move_id.with_user(self.csh).button_cancel()
        with self.assertRaisesRegex(UserError, 'Use the buttons of the distribution payment'):
            pay.move_id.with_user(self.csh).write({'state': 'cancel'})
        pay.with_user(self.csh).action_cancel()                       # a never-posted draft cancels as standard
        self.assertEqual(pay.state, 'cancel')
        with self.assertRaisesRegex(UserError, 'only while it is draft'):
            pay.with_user(self.csh).write({'dist_payment_kind': 'later_collection'})


@tagged('post_install', '-at_install')
class TestPaymentGate(Step5Common):
    """Assignment 19: live posting stays off until the supervisor reviews the candidate."""

    @patch.object(payment_module, 'DIST_PAYMENT_POSTING_ENABLED', False)
    def test_posting_refused_while_switch_off(self):
        """The refusal with the switch off (the shipped value is logged by TestReleaseSwitch and checked by the
        post-upgrade probe; the posting-enabled candidate differs by that line only)."""
        inv = self._sale(1, paid=self.price_a)
        self._close_day()
        pay = self._payment(amount=self.price_a)
        with self.assertRaisesRegex(UserError, 'not enabled yet'):
            pay.with_user(self.csh).action_post()
        with self.assertRaisesRegex(UserError, 'not enabled yet'):
            pay.move_id.with_user(self.csh).action_post()           # routed to the payment action
        with self.assertRaisesRegex(UserError, 'not enabled yet'):
            pay.move_id.with_user(self.csh)._post(soft=False)          # direct journal-entry post
        self.assertEqual((pay.state, inv.state, self.day.state), ('draft', 'synced', 'closing'))


@tagged('post_install', '-at_install')
class TestHandoverEffects(Step5Common):
    """SE-19 (DEC-109): SM-10-G2/G4, SM-03-T03/T04, BR-12, BR-26, FR-CSH-03/05/06/07/08, TS-02 rows 2–4."""

    def setUp(self):
        super().setUp()
        ENABLED.start()
        self.addCleanup(ENABLED.stop)
        self.inv1 = self._sale(2, paid=2 * self.price_a)
        self.inv2 = self._sale(1, paid=0.0)
        self._close_day()

    def test_full_handover_registers_and_clears(self):
        """TS-02 row 2: all paid cash handed → pre-invoices registered, unexplained 0; Cleared after Stock done."""
        self.assertEqual({self.inv1.state, self.inv2.state}, {'synced'})
        pay = self._payment(amount=2 * self.price_a)
        pay.with_user(self.csh).action_post()
        self.assertEqual((pay.state, self.inv1.state, self.inv2.state), ('posted', 'registered', 'registered'))
        self.assertEqual((self.day.handover_payment_id, self.day.amount_handed, self.day.amount_unexplained, self.day.state),
                         (pay, 2 * self.price_a, 0.0, 'closing'))
        self._stock_done()
        self.assertEqual(self.day.state, 'cleared')
        self.assertIn(self.csh.partner_id, pay.message_ids.author_id | self.inv1.message_ids.author_id)  # real actor
        with self.assertRaisesRegex(UserError, 'already has a posted cash handover: %s' % pay.name):    # BR-26
            self._payment(amount=1.0, button=False).with_user(self.csh).action_post()
        with self.assertRaisesRegex(UserError, 'cannot be changed'):                                    # posted lock
            pay.with_user(self.csh).write({'amount': 1.0})

    def test_shortage_pending_approval_and_reset(self):
        """SM-02-T03 / SM-02-T05 / SM-02-T06 / SM-03-T04 / TS-02 rows 3–4, FR-CSH-05 / FR-CSH-06 / FR-CSH-08: a short
        handover makes the day Pending with one activity for the warehouse's supervisors; W-03 approves (Cleared after
        Stock done); the reset reverts everything."""
        pay = self._payment(amount=self.price_a)
        pay.with_user(self.acc).action_post()
        self.assertEqual((self.day.state, self.day.amount_unexplained), ('pending', self.price_a))
        acts = self._activities()
        self.assertIn(self.sup, acts.user_id)
        self.assertNotIn(self.sup2, acts.user_id)                     # WH2 supervisor not notified
        self.assertEqual(len(acts), len(acts.user_id))                 # one per recipient
        with self.assertRaises(AccessError):
            self.day.with_user(self.whk).action_approve_cash()
        wiz = self.env['dist.cash.approve.wizard'].with_user(self.sup).create(
            {'distributor_day_id': self.day.id, 'reason_id': self.credit_reason.id})
        with self.assertRaisesRegex(UserError, 'applied automatically'):
            wiz.action_confirm()
        with self.assertRaises(AccessError):                           # opener only
            wiz.with_user(self.adm).action_confirm()
        wiz = self.env['dist.cash.approve.wizard'].with_user(self.sup).create(
            {'distributor_day_id': self.day.id, 'reason_id': self.shortage.id, 'note': 'counted twice'})
        wiz.action_confirm()
        self.assertEqual((self.day.state, self.day.cash_approved_amount, self.day.cash_approved_by_id, self.day.cash_reason_id),
                         ('closing', self.price_a, self.sup, self.shortage))
        self.assertFalse(self._activities())                           # closed on exit
        self._stock_done()
        self.assertEqual(self.day.state, 'cleared')
        pay.with_user(self.csh).action_draft()                         # SM-10-G4
        self.assertEqual((pay.state, self.inv1.state, self.inv2.state), ('draft', 'synced', 'synced'))
        self.assertEqual((self.day.cash_approved_on, self.day.cash_reason_id.id, self.day.state), (False, False, 'closing'))

    def test_approval_invalidated_by_cancellation(self):
        """SM-02-T07 / FR-CSH-07 (as amended): approved 1 unit short; cancelling a paid registered pre-invoice changes
        the difference → Pending again with a new activity (SM-03-T06)."""
        inv3 = self._sale_after_closing_fixture()
        pay = self._payment(amount=self.price_a)
        pay.with_user(self.csh).action_post()
        self.assertEqual(self.day.state, 'pending')
        self.env['dist.cash.approve.wizard'].with_user(self.sup).create(
            {'distributor_day_id': self.day.id, 'reason_id': self.shortage.id}).action_confirm()
        self.assertEqual(self.day.state, 'closing')
        self._cancel(inv3)
        self.assertEqual((inv3.state, self.day.state), ('cancelled', 'pending'))
        self.assertTrue(self._activities())

    def _sale_after_closing_fixture(self):
        """FIXTURE-ONLY: one more paid pre-invoice on the closing day (the app cannot send it after Start
        closing); the sold transfer is already done, so its cancellation creates a sold_reverse."""
        type(self).n += 1
        line = {'product_id': self.prod_a.id, 'qty_entered': 1, 'price_unit_base': self.price_a}
        return self.env['dist.pre.invoice']._dist_system().create({
            'name': 'PI/FIX/%s' % self.n, 'client_uuid': 'fix-%s' % self.n, 'distributor_day_id': self.day.id,
            'retailer_id': self.rt1.id, 'region_id': self.rt1.region_id.id, 'date_sale': fields.Datetime.now(),
            'synced_on': fields.Datetime.now(), 'currency_id': self.syp.id, 'amount_paid_at_sale': self.price_a,
            'company_id': self.c1.id, 'line_ids': [(0, 0, line)]})

    def test_zero_handover(self):
        """Q-S5-15 (P-S5-01: standard posts a zero payment): nothing handed for 2 units paid → Pending."""
        pay = self._payment(amount=0.0)
        pay.with_user(self.csh).action_post()
        self.assertEqual((pay.state, self.day.cash_confirmed, self.day.amount_unexplained, self.day.state),
                         ('posted', True, 2 * self.price_a, 'pending'))

    def test_post_guards(self):
        """§6.3: actor, scope, day state; a cancel from posted reverts; posted day refuses the reset."""
        pay = self._payment(amount=2 * self.price_a)
        for user in (self.sup, self.adm):
            with self.assertRaises(AccessError):
                pay.with_user(user).action_post()
        with self.assertRaises(AccessError):
            pay.with_user(self.csh2).action_post()                     # RR-04f-w
        pay.with_user(self.csh).action_post()
        self._stock_done()
        self.day._dist_system().write({'state': 'posted'})             # FIXTURE-ONLY: Day SO is Step 6
        with self.assertRaisesRegex(UserError, 'use a correction document'):
            pay.with_user(self.csh).action_cancel()
        self.assertEqual((pay.state, self.inv1.state), ('posted', 'registered'))
        self.day._dist_system().write({'state': 'cleared'})
        with self.assertRaisesRegex(UserError, 'Use the buttons of the distribution payment'):
            pay.move_id.with_user(self.csh).button_draft()
        pay.with_user(self.csh).action_cancel()                        # posted → cancel applies G4
        self.assertEqual((pay.state, self.inv1.state, self.day.state), ('cancel', 'synced', 'closing'))

    def test_open_day_refused(self):
        day = self.env['dist.distributor.day'].with_user(self.adm).create({'business_day_id': self.bd.id, 'distributor_id': self.d2.id})
        acc_pay = self.env['account.payment'].with_user(self.acc).with_context(**day._dist_payment_defaults('day_handover')).create({'amount': 0.0})
        with self.assertRaisesRegex(UserError, 'Closing, Pending or Cleared'):
            acc_pay.with_user(self.acc).action_post()
        self.assertEqual(acc_pay.state, 'draft')

    def test_rollback_with_accounting(self):
        """DEC-109: a failure after the standard post rolls back the journal entry and the module effects together."""
        pay = self._payment(amount=2 * self.price_a)
        def boom(records, posted):
            raise UserError('injected failure after the standard post')
        with patch.object(type(self.env['account.payment']), '_dist_se19_handover_effects', boom):
            with self.assertRaisesRegex(UserError, 'injected'), self.env.cr.savepoint():
                pay.with_user(self.csh).action_post()
        self.env.invalidate_all()
        self.assertEqual((pay.state, pay.move_id.state, self.inv1.state, self.day.state), ('draft', 'draft', 'synced', 'closing'))


@tagged('post_install', '-at_install')
class TestCollectionEffects(Step5Common):
    """SE-20 (DEC-109): X-21 draft selection vs M-17 posted link, SM-10-G3/G5, SM-05-T02/T03, FR-COL-03/04."""

    def setUp(self):
        super().setUp()
        ENABLED.start()
        self.addCleanup(ENABLED.stop)
        self.inv = self._sale(3)
        self.col1 = self._collect(self.inv, self.price_a)
        self.col2 = self._collect(self.inv, self.price_a)
        self._close_day()

    def test_draft_selection_then_post_and_reset(self):
        """SM-05-T03 / FR-COL-03 prefill; an editable draft selection registers and links nothing; a partial selection
        is refused (SDD-10, owner 2026-11-20: one payment covers every eligible collection); the complete one links
        exactly those collections; the reset reverts exactly those."""
        pay = self._payment('later_collection')
        self.assertEqual((pay.dist_collection_ids, pay.amount), (self.col1 | self.col2, 2 * self.price_a))
        pay.with_user(self.csh).write({'dist_collection_ids': [(6, 0, self.col1.ids)], 'amount': self.price_a})
        self.assertEqual((self.col1.state, self.col1.payment_id.id), ('synced', False))      # draft: no link
        with self.assertRaises(UserError):
            self.col1.with_user(self.csh).write({'payment_id': pay.id})                       # CSH: no direct write
        with self.assertRaisesRegex(UserError, 'must cover every synced collection of the day; missing: %s' % self.col2.name):
            pay.with_user(self.csh).action_post()
        self.assertEqual((pay.state, self.col1.state, self.col1.payment_id.id), ('draft', 'synced', False))
        pay.with_user(self.csh).write({'dist_collection_ids': [(6, 0, (self.col1 | self.col2).ids)], 'amount': 2 * self.price_a})
        pay.with_user(self.csh).action_post()
        self.assertEqual({(c.state, c.payment_id) for c in self.col1 | self.col2}, {('registered', pay)})
        self.assertEqual(self.day.amount_unexplained, 0.0)                                     # BR-29
        with self.assertRaisesRegex(UserError, 'already has a posted later-collection payment'):  # SDD-10
            self._payment('later_collection', collections=self.col2, amount=self.price_a, button=False).with_user(self.csh).action_post()
        pay.with_user(self.csh).action_draft()
        self.assertEqual({(c.state, c.payment_id.id) for c in self.col1 | self.col2}, {('synced', False)})

    def test_reset_and_repost_after_the_eligible_set_changes(self):
        """Reversal then a changed eligible set (W-08 after the reset): the stale selection is refused, the
        corrected complete selection reposts and links only the remaining collection."""
        pay = self._payment('later_collection')
        pay.with_user(self.csh).action_post()
        pay.with_user(self.csh).action_draft()
        self.env['dist.collection.cancel.wizard'].with_user(self.sup).create(
            {'collection_id': self.col2.id, 'reason_id': self.cancel_reason.id}).action_confirm()
        with self.assertRaisesRegex(UserError, 'is cancelled'):
            pay.with_user(self.csh).action_post()
        pay.with_user(self.csh).write({'dist_collection_ids': [(6, 0, self.col1.ids)], 'amount': self.price_a})
        pay.with_user(self.csh).action_post()
        self.assertEqual((pay.state, self.col1.payment_id, self.col2.state, self.col2.payment_id.id),
                         ('posted', pay, 'cancelled', False))
        pay.with_user(self.csh).action_cancel()                        # cancel from posted reverts once
        self.assertEqual((pay.state, self.col1.state, self.col1.payment_id.id), ('cancel', 'synced', False))

    def test_selection_guards(self):
        """FR-COL-04 and §6.3 rows: empty, foreign, inaccessible and cancelled selections, amount mismatch;
        nothing written."""
        empty = self._payment('later_collection', collections=self.env['dist.collection'], amount=1.0)
        with self.assertRaisesRegex(UserError, 'at least one collection'):
            empty.with_user(self.csh).action_post()
        pay = self._payment('later_collection', amount=self.price_a)
        with self.assertRaisesRegex(UserError, 'must equal the total of its collections'):
            pay.with_user(self.csh).action_post()
        day2 = self.env['dist.distributor.day'].with_user(self.adm).create({'business_day_id': self.bd.id, 'distributor_id': self.d2.id})
        self.env['stock.quant']._update_available_quantity(self.prod_a, self.v2.location_id, 2)
        foreign = self._collect(self._sale(1, day=day2, retailer=self.rt_r2), self.price_a, day=day2)
        acc_pay = self._payment('later_collection', user=self.acc)
        acc_pay.with_user(self.acc).write({'dist_collection_ids': [(4, foreign.id)], 'amount': 3 * self.price_a})
        with self.assertRaisesRegex(UserError, 'belongs to another distributor'):
            acc_pay.with_user(self.acc).action_post()
        pay.with_user(self.csh).write({'dist_collection_ids': [(4, foreign.id)], 'amount': 3 * self.price_a})
        # a WH2 row the cashier's read would hide: the complete selection is checked, without naming it
        with self.assertRaisesRegex(UserError, 'outside your access') as err:
            pay.with_user(self.csh).action_post()
        self.assertNotIn(foreign.name, str(err.exception))
        self.env.invalidate_all()   # a new cashier request: no relation values cached from other users' reads
        pay.with_user(self.csh).write({'dist_collection_ids': [(3, foreign.id)], 'amount': 2 * self.price_a})
        with self.assertRaisesRegex(UserError, 'outside your access'):  # standard Odoo keeps relation rows the cashier cannot read
            pay.with_user(self.csh).action_post()
        self.env.invalidate_all()   # a new accountant request
        pay.with_user(self.acc).write({'dist_collection_ids': [(3, foreign.id)]})    # an unscoped accountant clears it
        self.env['dist.collection.cancel.wizard'].with_user(self.sup).create(
            {'collection_id': self.col2.id, 'reason_id': self.cancel_reason.id}).action_confirm()
        with self.assertRaisesRegex(UserError, 'is cancelled'):
            pay.with_user(self.csh).action_post()
        self.assertEqual((pay.state, self.col1.state, self.col1.payment_id.id, foreign.state), ('draft', 'synced', False, 'synced'))
        with self.assertRaisesRegex(ValidationError, 'Only a later-collection payment'):
            self._payment(amount=0.0).with_user(self.csh).write({'dist_collection_ids': [(6, 0, self.col1.ids)]})

    def test_dec110_timing(self):
        """DEC-110 (SRS v1.12): later collections are registered only after Start closing and while the Business
        Day is open; after the BD closes, the button, posting and reversal are refused."""
        open_day = self.env['dist.distributor.day'].with_user(self.adm).create({'business_day_id': self.bd.id, 'distributor_id': self.d2.id})
        with self.assertRaisesRegex(UserError, 'after closing has started'):
            open_day.with_user(self.acc).action_register_collections()
        posted = self._payment('later_collection')
        posted.with_user(self.csh).action_post()
        draft_pay = self._payment('later_collection', collections=self.col1, amount=self.price_a, button=False)
        self.bd._dist_system().write({'state': 'closed'})              # what a released close writes
        with self.assertRaisesRegex(UserError, 'is closed; use a correction document'):
            self.day.with_user(self.csh).action_register_collections()
        with self.assertRaisesRegex(UserError, 'is closed; use a correction document'):
            posted.with_user(self.csh).action_draft()
        with self.assertRaisesRegex(UserError, 'is closed; use a correction document'):
            posted.with_user(self.acc).action_cancel()
        with self.assertRaises(UserError):
            draft_pay.with_user(self.csh).action_post()
        self.assertEqual({(c.state, c.payment_id) for c in self.col1 | self.col2}, {('registered', posted)})

    def test_l2_lock_order_batch(self):
        """Assignment 21 / Q-S6-02 (L2): a batch of later-collection payments of two distributor-days (given in
        reverse order) locks the collection Business Day, then both days ascending, then every collection row
        ascending in one statement, before the standard post; the batch reset takes the same order."""
        day2 = self.env['dist.distributor.day'].with_user(self.adm).create({'business_day_id': self.bd.id, 'distributor_id': self.d2.id})
        self.env['stock.quant']._update_available_quantity(self.prod_a, self.v2.location_id, 2)
        col3 = self._collect(self._sale(1, day=day2, retailer=self.rt_r2), self.price_a, day=day2)
        day2.with_user(self.adm).action_start_closing()
        p1 = self._payment('later_collection', user=self.acc)
        p2 = self._payment('later_collection', user=self.acc, day=day2)
        order = []
        def recorder(model, method):
            cls = type(self.env[model])
            original = getattr(cls, method)
            def record(records):
                order.append((records._name, tuple(sorted(records.ids))))
                return original(records)
            return patch.object(cls, method, record)
        with recorder('dist.business.day', '_dist_lock_versioned'), recorder('dist.distributor.day', '_dist_lock_versioned'),                 recorder('dist.collection', '_dist_lock'):
            (p2 | p1).with_user(self.acc).action_post()
            posted_order, order[:] = list(order), []
            (p2 | p1).with_user(self.acc).action_draft()
        expected = [('dist.business.day', (self.bd.id,)), ('dist.distributor.day', tuple(sorted((self.day | day2).ids))),
                    ('dist.collection', tuple(sorted((self.col1 | self.col2 | col3).ids)))]
        self.assertEqual(posted_order, expected)
        self.assertEqual(order, expected)
        self.assertEqual({c.state for c in self.col1 | self.col2 | col3}, {'synced'})

    def test_failure_after_standard_post_rolls_back(self):
        """A failure inside SE-20 after the standard post leaves payment, entry and collections unchanged."""
        pay = self._payment('later_collection')
        def boom(records, posted, collections):
            raise UserError('injected SE-20 failure')
        with patch.object(type(self.env['account.payment']), '_dist_se20_collection_effects', boom):
            with self.assertRaisesRegex(UserError, 'injected'), self.env.cr.savepoint():
                pay.with_user(self.csh).action_post()
        self.env.invalidate_all()
        self.assertEqual((pay.state, pay.move_id.state, self.col1.state, self.col1.payment_id.id), ('draft', 'draft', 'synced', False))


@tagged('post_install', '-at_install')
class TestStandardTransition(Step5Common):
    """Assignment 20: SE-19/SE-20 run only after the actual standard transition, exactly once, on the records
    checked for it; batch operations; the journal entry keeps the payment invariants; menu roles."""

    def setUp(self):
        super().setUp()
        ENABLED.start()
        self.addCleanup(ENABLED.stop)
        self.inv = self._sale(2, paid=2 * self.price_a)
        self._close_day()

    def test_non_transition_aborts(self):
        """INT-ODOO-05: The standard post returns without posting (simulated): nothing is registered and the call
        fails."""
        pay = self._payment(amount=2 * self.price_a)
        Move = type(self.env['account.move'])
        with patch.object(Move, '_post', lambda moves, soft=True: moves.browse()):
            with self.assertRaisesRegex(UserError, 'did not complete'), self.env.cr.savepoint():
                pay.with_user(self.csh).action_post()
        self.env.invalidate_all()
        self.assertEqual((pay.state, self.inv.state, self.day.handover_payment_id.id), ('draft', 'synced', False))
        pay.with_user(self.csh).action_post()
        with patch.object(Move, 'button_draft', lambda moves: None):
            with self.assertRaisesRegex(UserError, 'did not complete'), self.env.cr.savepoint():
                pay.with_user(self.csh).action_draft()
        self.env.invalidate_all()
        self.assertEqual((pay.state, self.inv.state), ('posted', 'registered'))

    def test_failure_after_standard_reset_rolls_back(self):
        pay = self._payment(amount=2 * self.price_a)
        pay.with_user(self.csh).action_post()
        def boom(records, posted):
            raise UserError('injected SE-19 failure')
        with patch.object(type(self.env['account.payment']), '_dist_se19_handover_effects', boom):
            with self.assertRaisesRegex(UserError, 'injected'), self.env.cr.savepoint():
                pay.with_user(self.csh).action_draft()
        self.env.invalidate_all()
        self.assertEqual((pay.state, pay.move_id.state, self.inv.state, self.day.handover_payment_id), ('posted', 'posted', 'registered', pay))

    def test_batch_post_and_reset(self):
        """Two days in one call (ACC, unscoped): each day's pre-invoices are registered once; one batch reset
        reverts both; a mixed batch with an ordinary payment posts it as standard."""
        day2 = self.env['dist.distributor.day'].with_user(self.adm).create({'business_day_id': self.bd.id, 'distributor_id': self.d2.id})
        self.env['stock.quant']._update_available_quantity(self.prod_a, self.v2.location_id, 2)
        inv2 = self._sale(1, day=day2, retailer=self.rt_r2, paid=self.price_a)
        day2.with_user(self.adm).action_start_closing()
        p1 = self._payment(amount=2 * self.price_a, user=self.acc)
        p2 = self._payment(amount=self.price_a, user=self.acc, day=day2)
        ordinary = self.env['account.payment'].with_user(self.acc).create({
            'payment_type': 'inbound', 'partner_type': 'customer', 'amount': 5.0, 'journal_id': self.journal.id,
            'partner_id': self.env['res.partner'].create({'name': 'Batch other'}).id})
        Payment = type(self.env['account.payment'])
        original, calls = Payment._dist_se19_handover_effects, []
        def spy(records, posted):
            calls.append((sorted(records.ids), posted))
            return original(records, posted)
        with patch.object(Payment, '_dist_se19_handover_effects', spy):
            (p1 | p2 | ordinary).with_user(self.acc).action_post()
        self.assertEqual(calls, [(sorted((p1 | p2).ids), True)])          # once, only the checked handovers
        self.assertEqual({p.state for p in p1 | p2 | ordinary}, {'posted'})
        self.assertEqual((self.inv.state, inv2.state, self.day.handover_payment_id, day2.handover_payment_id),
                         ('registered', 'registered', p1, p2))
        (p1 | p2).with_user(self.acc).action_draft()
        self.assertEqual((self.inv.state, inv2.state, p1.state, p2.state), ('synced', 'synced', 'draft', 'draft'))

    # ------------------------------------------------------------------ assignment 21: journal-entry authority
    def _income_account(self):
        Account = self.env['account.account'].with_company(self.c1)
        return Account.search([('account_type', '=', 'income'), ('company_id', '=', self.c1.id)], limit=1) or \
            Account.create({'code': 'DTINC', 'name': 'Dist test income', 'account_type': 'income'})

    def _ordinary_entry(self, amount=10.0, partner=None, user=None):
        """An ordinary journal entry (no payment) by the accountant."""
        receivable = self.customer.with_company(self.c1).property_account_receivable_id
        partner = partner or self.env['res.partner'].create({'name': 'Ordinary entry partner'})
        return self.env['account.move'].with_user(user or self.acc).create({
            'move_type': 'entry', 'journal_id': self.journal.id, 'date': fields.Date.today(), 'line_ids': [
                (0, 0, {'account_id': receivable.id, 'partner_id': partner.id, 'balance': amount, 'name': 'debit'}),
                (0, 0, {'account_id': self._income_account().id, 'partner_id': partner.id, 'balance': -amount, 'name': 'credit'})]})

    def _assert_direct_edits_refused(self, pay, users):
        """Every direct route to the payment's journal entry, with and without the standard synchronization
        option and with forged authority values, is refused for the given users; nothing changes."""
        other = self.env['res.partner'].create({'name': 'Entry other'})
        ordinary = self._ordinary_entry()
        receivable = pay.destination_account_id
        snapshot = (pay.amount, pay.partner_id, pay.move_id.partner_id, sorted(pay.move_id.line_ids.mapped('balance')),
                    pay.move_id.line_ids.ids, pay.move_id.state)
        contexts = ({}, {'skip_account_move_synchronization': True}, {'dist_payment_authority': 'forged'},
                    {'dist_payment_authority': True}, {'dist_payment_authority': [pay.id]})
        for user in users:
            move = pay.move_id.with_user(user)
            line = move.line_ids.filtered(lambda l: l.account_id == receivable)[:1]
            for ctx in contexts:
                m, l = move.with_context(**ctx), line.with_context(**ctx)
                Line = self.env['account.move.line'].with_user(user).with_context(**ctx)
                attempts = [
                    ('header partner', lambda: m.write({'partner_id': other.id})),
                    ('header date', lambda: m.write({'date': '2026-01-01'})),
                    ('header lines command', lambda: m.write({'line_ids': [(1, line.id, {'balance': 1.0})]})),
                    ('line edit', lambda: l.write({'balance': 1.0})),
                    ('line partner', lambda: l.write({'partner_id': other.id})),
                    ('line removal', lambda: l.unlink()),
                    ('line creation', lambda: Line.create({'move_id': move.id, 'account_id': receivable.id, 'balance': 1.0, 'name': 'x'})),
                    ('line creation by default', lambda: Line.with_context(default_move_id=move.id).create(
                        {'account_id': receivable.id, 'balance': 1.0, 'name': 'x'})),
                    ('relocation out', lambda: l.write({'move_id': ordinary.id})),
                    ('relocation in', lambda: ordinary.line_ids[:1].with_user(user).with_context(**ctx).write({'move_id': move.id})),
                    ('attach other entry', lambda: ordinary.with_user(user).with_context(**ctx).write({'payment_id': pay.id})),
                    ('new entry for payment', lambda: self.env['account.move'].with_user(user).with_context(**ctx).create(
                        {'move_type': 'entry', 'journal_id': self.journal.id, 'payment_id': pay.id})),
                    ('entry removal', lambda: m.unlink()),
                    ('entry state', lambda: m.write({'state': 'cancel'})),
                ]
                for label, attempt in attempts:
                    with self.subTest(user=user.login, ctx=str(ctx), attempt=label):
                        with self.assertRaisesRegex(UserError, 'cannot be edited directly|Use the buttons'), self.env.cr.savepoint():
                            attempt()
        self.env.invalidate_all()
        self.assertEqual((pay.amount, pay.partner_id, pay.move_id.partner_id, sorted(pay.move_id.line_ids.mapped('balance')),
                          pay.move_id.line_ids.ids, pay.move_id.state), snapshot)

    def test_direct_journal_edits_refused(self):
        """Assignment 21 item 1: the standard ``skip_account_move_synchronization`` option is no authority;
        draft and posted entries, header and lines (edit, creation incl. ``default_move_id`` (refused before the
        standard create, which needs an explicit ``move_id`` in 17.0), relocation in
        and out, removal), entry creation, attachment and state changes are refused outside the payment."""
        pay = self._payment(amount=2 * self.price_a)
        self._assert_direct_edits_refused(pay, (self.csh, self.acc))              # draft entry
        # the entry's Post button is routed by standard 17.0 to the payment's own action_post: guards and SE-19 run
        pay.move_id.with_user(self.acc).action_post()
        self.assertEqual((pay.state, self.inv.state, self.day.handover_payment_id), ('posted', 'registered', pay))
        self._assert_direct_edits_refused(pay, (self.acc,))                       # posted entry
        with self.assertRaisesRegex(UserError, 'Use the buttons'):
            pay.move_id.with_user(self.acc).button_draft()
        self.assertEqual((pay.state, self.inv.state), ('posted', 'registered'))

    def _assert_effective_defaults_refused(self, pay, users):
        """Creation links taken from context defaults and from stored defaults (``ir.default``) are checked like
        explicit values: a line on the payment's entry, a new entry attached to the payment, and a distribution
        payment reusing an existing entry are refused; nothing changes."""
        Default = self.env['ir.default']
        receivable = pay.destination_account_id
        lines_before = pay.move_id.line_ids.ids
        for user in users:
            Line = self.env['account.move.line'].with_user(user)
            Move = self.env['account.move'].with_user(user)
            context = self.day._dist_payment_defaults('day_handover')
            Payment = self.env['account.payment'].with_user(user).with_context(**context)
            vals = dict(Payment.default_get(['journal_id']), amount=1.0)
            attempts = [
                ('line: context default', lambda: Line.with_context(default_move_id=pay.move_id.id).create(
                    {'account_id': receivable.id, 'balance': 1.0, 'name': 'x'})),
                ('entry: context default', lambda: Move.with_context(default_payment_id=pay.id).create(
                    {'move_type': 'entry', 'journal_id': self.journal.id})),
                ('payment: context default entry', lambda: Payment.with_context(default_move_id=pay.move_id.id).create(dict(vals))),
            ]
            stored = [
                ('line: stored default', 'account.move.line', 'move_id', pay.move_id.id,
                 lambda: Line.create({'account_id': receivable.id, 'balance': 1.0, 'name': 'x'})),
                ('entry: stored default', 'account.move', 'payment_id', pay.id,
                 lambda: Move.create({'move_type': 'entry', 'journal_id': self.journal.id})),
                ('payment: stored default entry', 'account.payment', 'move_id', pay.move_id.id, lambda: Payment.create(dict(vals))),
            ]
            for label, attempt in attempts:
                with self.subTest(user=user.login, attempt=label):
                    with self.assertRaisesRegex(UserError, 'cannot be edited directly|creates its own journal entry'),                             self.env.cr.savepoint():
                        attempt()
            for label, model, field, value, attempt in stored:
                with self.subTest(user=user.login, attempt=label):
                    with self.env.cr.savepoint():
                        Default.set(model, field, value, user_id=user.id)
                        with self.assertRaisesRegex(UserError, 'cannot be edited directly|creates its own journal entry'):
                            attempt()
                        Default.search([('field_id.model', '=', model), ('field_id.name', '=', field),
                                        ('user_id', '=', user.id)]).unlink()
                        self.env.registry.clear_cache()
        self.env.invalidate_all()
        self.assertEqual(pay.move_id.line_ids.ids, lines_before)
        self.assertEqual(self.env['account.move'].search_count([('payment_id', '=', pay.id)]), 1)

    def test_effective_defaults_refused(self):
        """Assignment 22: the effective payment / journal-entry links at creation, from supported context defaults
        and stored defaults, are checked for draft and posted distribution payments; an ordinary entry used as a
        stored default still receives lines."""
        pay = self._payment(amount=2 * self.price_a)
        self._assert_effective_defaults_refused(pay, (self.csh, self.acc))
        pay.with_user(self.csh).action_post()
        self._assert_effective_defaults_refused(pay, (self.acc,))
        ordinary = self._ordinary_entry()
        income = self._income_account()
        self.env['ir.default'].set('account.move.line', 'move_id', ordinary.id, user_id=self.acc.id)
        Line = self.env['account.move.line'].with_user(self.acc)
        added = Line.create([{'move_id': ordinary.id, 'account_id': income.id, 'balance': 2.0, 'name': 'a'},
                             {'move_id': ordinary.id, 'account_id': income.id, 'balance': -2.0, 'name': 'b'}])
        self.assertEqual(added.move_id, ordinary)
        self.env['ir.default'].search([('field_id.model', '=', 'account.move.line'), ('field_id.name', '=', 'move_id')]).unlink()

    def test_supported_payment_operations(self):
        """The payment's own interfaces still maintain its entry: draft amount edit (standard synchronization),
        create from the form, delete a draft, post, reset, post again, cancel."""
        pay = self._payment(amount=self.price_a)
        pay.with_user(self.csh).write({'amount': 2 * self.price_a})
        self.assertEqual(sorted(abs(b) for b in pay.move_id.line_ids.mapped('balance')), [2 * self.price_a] * 2)
        self.assertEqual(pay.move_id.partner_id, self.customer)
        spare = self._payment(amount=1.0, user=self.acc)
        spare_move = spare.move_id
        spare.with_user(self.acc).unlink()
        self.assertFalse(spare_move.exists())
        pay.with_user(self.csh).action_post()
        pay.with_user(self.csh).action_draft()
        pay.with_user(self.csh).action_post()
        self.assertEqual((pay.state, pay.move_id.state, self.inv.state), ('posted', 'posted', 'registered'))
        pay.with_user(self.acc).action_cancel()
        self.assertEqual((pay.state, self.inv.state), ('cancel', 'synced'))
        with self.assertRaisesRegex(UserError, 'creates its own journal entry'):
            self.env['account.payment'].with_user(self.acc).create({
                'payment_type': 'inbound', 'partner_type': 'customer', 'partner_id': self.customer.id, 'amount': 1.0,
                'journal_id': self.journal.id, 'dist_payment_kind': 'day_handover', 'dist_distributor_id': self.d1.id,
                'dist_business_day_id': self.bd.id, 'move_id': self._ordinary_entry().id})

    def test_ordinary_entries_and_reconciliation(self):
        """Ordinary accounting is unaffected: an accountant creates, edits (header, lines, added lines),
        posts, resets and deletes an ordinary entry; a posted distribution payment reconciles and unreconciles
        with an ordinary receivable entry of the Distribution Customer; an ordinary payment keeps its standard
        synchronization."""
        entry = self._ordinary_entry()
        income = self._income_account()
        entry.write({'ref': 'edited', 'line_ids': [(1, entry.line_ids[0].id, {'balance': 12.0}),
                                                    (1, entry.line_ids[1].id, {'balance': -12.0})]})
        extra = self.env['account.move.line'].with_user(self.acc).create(
            [{'move_id': entry.id, 'account_id': income.id, 'balance': 1.0, 'name': 'extra'},
             {'move_id': entry.id, 'account_id': income.id, 'balance': -1.0, 'name': 'extra'}])
        extra.unlink()
        entry.action_post()
        entry.button_draft()
        entry.unlink()
        pay = self._payment(amount=2 * self.price_a)
        pay.with_user(self.csh).action_post()
        receivable = pay.destination_account_id
        debt = self._ordinary_entry(amount=2 * self.price_a, partner=self.customer)
        debt.action_post()
        lines = (pay.move_id.line_ids | debt.line_ids).filtered(lambda l: l.account_id == receivable)
        lines.with_user(self.acc).reconcile()
        self.assertTrue(all(lines.mapped('reconciled')))
        lines.with_user(self.acc).remove_move_reconcile()
        self.assertFalse(any(lines.mapped('reconciled')))
        self.assertEqual((pay.state, pay.amount, pay.move_id.state), ('posted', 2 * self.price_a, 'posted'))
        ordinary = self.env['account.payment'].with_user(self.acc).create({
            'payment_type': 'inbound', 'partner_type': 'customer', 'amount': 5.0, 'journal_id': self.journal.id,
            'partner_id': self.env['res.partner'].create({'name': 'Ordinary payer'}).id})
        ordinary.move_id.with_user(self.acc).write({'ref': 'ordinary edit'})
        ordinary.write({'amount': 6.0})
        ordinary.action_post()
        ordinary.action_draft()
        self.assertEqual(sorted(abs(b) for b in ordinary.move_id.line_ids.mapped('balance')), [6.0, 6.0])

    def test_payments_menu_roles(self):
        """FR-CSH-09 / Part 09 (owner decision 2026-11-20): CSH, ACC, AUD only."""
        menu = self.env.ref('dist_van_sales.menu_dist_payment')
        Menu = self.env['ir.ui.menu']
        for user, visible in ((self.csh, True), (self.acc, True), (self.aud, True),
                              (self.sup, False), (self.adm, False), (self.whk, False)):
            self.assertEqual(menu.id in Menu.with_user(user)._visible_menu_ids(), visible, user.login)


@tagged('post_install', '-at_install')
class TestSoldEdgeCases(Step4Common):
    """Assignment 19 item 3 (S-3): effective defaults, completed transfers, re-selected detailed operations and
    the per-product invariant on every completion path."""

    def setUp(self):
        super().setUp()
        self._sale(2)
        self.day.with_user(self.whk).action_start_closing()
        self.sold = self._sold()

    def test_move_through_effective_default_refused(self):
        Move = self.env['stock.move'].with_user(self.whk).with_context(default_picking_id=self.sold.id)
        with self.assertRaisesRegex(UserError, 'Lines cannot be added to a sold transfer'):
            Move.create({'name': 'x', 'product_id': self.prod_b.id, 'product_uom_qty': 1, 'product_uom': self.prod_b.uom_id.id,
                         'location_id': self.sold.location_id.id, 'location_dest_id': self.sold.location_dest_id.id})
        with self.assertRaisesRegex(UserError, 'Lines cannot be added to a sold transfer'):
            with Form(self.sold.with_user(self.whk)) as form:
                with form.move_ids_without_package.new() as line:
                    line.product_id = self.prod_b
                    line.product_uom_qty = 1

    def test_reselected_detailed_operations(self):
        sold = self.sold.with_user(self.whk)
        sold.action_assign()
        sold.do_unreserve()
        sold.action_assign()
        Line = self.env['stock.move.line'].with_user(self.whk)
        with self.assertRaisesRegex(UserError, 'Lines cannot be added|from the van to the Delivery location only'):
            Line.create({'picking_id': sold.id, 'product_id': self.prod_b.id, 'quantity': 1,
                         'location_id': sold.location_id.id, 'location_dest_id': sold.location_dest_id.id})
        extra = Line.create({'picking_id': sold.id, 'product_id': self.prod_a.id, 'quantity': 1,
                             'location_id': sold.location_id.id, 'location_dest_id': sold.location_dest_id.id})
        self.assertEqual(extra.move_id, sold.move_ids)                 # attached to the existing move
        sold.move_ids.picked = True
        with self.assertRaisesRegex(UserError, 'validated in full'):    # 3 picked for a demand of 2
            sold.button_validate()
        extra.unlink()
        lines = sold.move_ids.move_line_ids
        lines[0].quantity = 1
        Line.create({'move_id': sold.move_ids.id, 'picking_id': sold.id, 'product_id': self.prod_a.id, 'quantity': 1,
                     'location_id': sold.location_id.id, 'location_dest_id': sold.location_dest_id.id})
        sold.move_ids.picked = True
        sold.button_validate()                                          # 1 + 1 re-selected = full demand
        self.assertEqual(sold.state, 'done')

    def test_completed_sold_transfer_frozen(self):
        self._validate(self.sold)
        line = self.sold.move_line_ids.with_user(self.whk)
        with self.assertRaisesRegex(UserError, 'completed sold transfer cannot be changed'):
            line.quantity = 1
        with self.assertRaisesRegex(UserError, 'completed sold transfer cannot be changed'):
            self.sold.move_ids.with_user(self.whk).quantity = 5
        with self.assertRaisesRegex(UserError, 'completed sold transfer cannot be changed'):
            self.env['stock.move.line'].with_user(self.whk).create({
                'move_id': self.sold.move_ids.id, 'product_id': self.prod_a.id, 'quantity': 1,
                'location_id': self.sold.location_id.id, 'location_dest_id': self.sold.location_dest_id.id})
        self.sold.with_user(self.whk).action_toggle_is_locked()         # unlocking alone changes nothing
        self.assertEqual(self._on_hand(), 2.0)

    def test_direct_completion_checks_pre_invoice_totals(self):
        """The catch-all ``stock.move._action_done`` enforces the per-product totals as well (a path that
        bypasses button_validate). FIXTURE-ONLY: the demand is changed through the system marker."""
        move = self.sold.move_ids
        move.with_context(dist_system_write=_SYSTEM_TOKEN).write({'product_uom_qty': 1})
        self.sold.with_user(self.whk).action_assign()
        move.with_user(self.whk).quantity = 1
        move.picked = True
        with self.assertRaisesRegex(UserError, 'no longer matches the pre-invoices'):
            move.with_user(self.whk)._action_done()
