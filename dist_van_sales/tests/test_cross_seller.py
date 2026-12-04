"""DEC-112 (D-02 option A): another seller's open debt, through SE-32 ``api.debt_lookup`` and the staged
collection service (FIXTURE-ONLY: the API route waits for the Step 7 contract)."""
import re

from odoo import fields
from odoo.exceptions import AccessError
from odoo.tests import tagged

from ..models.dist_pre_invoice import DistSyncError
from .test_step4 import Step4Common

DEC112_FIELDS = {'ref', 'retailer_id', 'sale_date', 'currency', 'amount_due'}


@tagged('post_install', '-at_install')
class TestCrossSellerDebt(Step4Common):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        # FIXTURE-ONLY: a van for d3 (region r1, like d1), linked as in the common fixture (W-02 not available)
        cls.v3 = env['dist.vehicle'].with_user(cls.adm).create({'name': 'Van 3', 'plate_number': 'DEF-456',
                                                               'home_warehouse_id': cls.wh1.id, 'default_template_id': cls.tpl1.id})
        cls.v3.sudo()._dist_system().write({'distributor_id': cls.d3.id})
        env['dist.assignment.history'].with_user(cls.adm)._dist_record_assignment(
            cls.d3, 'vehicle', vehicle=cls.v3, handover_mode='zero_stock')
        cls.day3 = env['dist.distributor.day'].with_user(cls.sup).create({'business_day_id': cls.bd.id, 'distributor_id': cls.d3.id})

    def _lookup(self, distributor, day, ref=None):
        """SE-32 called in the distributor's own environment (RR-02/RR-03 apply)."""
        user = distributor.user_id
        return self.env['dist.pre.invoice'].with_user(user)._dist_se32_debt_lookup(day.with_user(user), ref)

    def _collect_ref(self, ref, amount, day=None):
        type(self).n += 1
        return self.env['dist.collection']._dist_create_from_sync(day or self.day3, {
            'client_uuid': 'xcol-%s-%s' % (self.id(), self.n), 'debt_ref': ref, 'amount': amount,
            'date_collected': fields.Datetime.now()})

    def test_lookup_returns_only_the_dec112_fields(self):
        inv = self._sale(2)
        rows = self._lookup(self.d3, self.day3)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(set(row), DEC112_FIELDS, 'no total, seller, number, id or client UUID')
        self.assertRegex(row['ref'], r'^REF-[A-Z2-7]{12}$')
        self.assertNotIn(inv.name, str(row))
        self.assertNotIn(self.d1.code, row['ref'])
        self.assertEqual((row['retailer_id'], row['currency'], row['amount_due']),
                         (self.rt1.id, inv.currency_id.name, inv.amount_due))
        self.assertEqual(row['sale_date'], fields.Date.to_string(fields.Datetime.context_timestamp(inv, inv.date_sale).date()))
        # the collector still cannot read the seller's pre-invoice itself
        with self.assertRaises(AccessError):
            inv.with_user(self.d3.user_id).read(['amount_total'])

    def test_lookup_scope(self):
        """Own sales, other regions, cancelled and fully paid sales are not listed; an archived retailer's
        open debt stays listed (FR-RET-08)."""
        inv = self._sale(1)
        self._sale(1, paid=self.price_a)                                     # fully paid at sale
        self._cancel(self._sale(1))                                          # cancelled
        self.assertEqual(self._lookup(self.d1, self.day), [], 'the seller sees his own sales through RR-02b only')
        day2 = self.env['dist.distributor.day'].with_user(self.adm).create({'business_day_id': self.bd.id, 'distributor_id': self.d2.id})
        self.assertEqual(self._lookup(self.d2, day2), [], 'retailer of another region')
        self.assertEqual([r['ref'] for r in self._lookup(self.d3, self.day3)], [inv.dist_debt_ref])
        self.rt1._dist_system().write({'active': False})
        self.assertEqual(len(self._lookup(self.d3, self.day3)), 1)

    def test_collect_on_the_collectors_own_day(self):
        inv = self._sale(2)
        due = inv.amount_due
        col = self._collect_ref(inv.dist_debt_ref, self.price_a)
        self.assertEqual((col.distributor_day_id, col.distributor_id, col.warehouse_id, col.pre_invoice_id, col.state),
                         (self.day3, self.d3, self.day3.warehouse_id, inv, 'synced'))
        self.assertTrue(col.name.startswith('COL/%s/' % self.d3.code))
        inv.invalidate_recordset()
        self.assertAlmostEqual(inv.amount_due, due - self.price_a)
        self.assertAlmostEqual(self._lookup(self.d3, self.day3)[0]['amount_due'], due - self.price_a)
        self.assertEqual(col.with_user(self.d3.user_id).read(['amount'])[0]['amount'], self.price_a)

    def test_codes_and_rechecks(self):
        inv = self._sale(1)
        ref = inv.dist_debt_ref
        with self.assertRaisesRegex(DistSyncError, 'NOT_FOUND'), self.env.cr.savepoint():
            self._collect_ref('REF-AAAAAAAAAAAA', 1)
        with self.assertRaisesRegex(DistSyncError, 'COLLECTION_EXCEEDS_DUE') as cm, self.env.cr.savepoint():
            self._collect_ref(ref, inv.amount_due * 2)
        self.assertNotIn(inv.name, str(cm.exception), 'the seller\'s number is never disclosed')
        with self.assertRaisesRegex(DistSyncError, 'NOT_FOUND'), self.env.cr.savepoint():
            self._collect_ref(ref, inv.amount_due, day=self.day)          # the seller uses his own path
        self.rt1._dist_system().write({'region_id': self.r2.id})           # no longer visible to d3
        with self.assertRaisesRegex(DistSyncError, 'NOT_FOUND'), self.env.cr.savepoint():
            self._collect_ref(ref, 1)
        self.rt1._dist_system().write({'region_id': self.r1.id})
        self.day3._dist_system().write({'state': 'closing'})
        with self.assertRaisesRegex(DistSyncError, 'DAY_LOCKED'), self.env.cr.savepoint():
            self._collect_ref(ref, 1)
        self.day3._dist_system().write({'state': 'open'})
        self._cancel(inv)
        with self.assertRaisesRegex(DistSyncError, 'NOT_FOUND'):
            self._collect_ref(ref, 1)

    def test_debt_reference_random_and_backfilled(self):
        a, b = self._sale(1), self._sale(1)
        self.assertNotEqual(a.dist_debt_ref, b.dist_debt_ref)
        a._dist_system().write({'dist_debt_ref': False})
        self.env['dist.pre.invoice']._dist_init_debt_refs()
        self.assertTrue(re.match(r'^REF-[A-Z2-7]{12}$', a.dist_debt_ref))
        self.assertNotIn('dist_debt_ref', a.copy_data()[0])
