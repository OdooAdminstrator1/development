"""Final backend acceptance (2026-11-27): requirement parts that had no test of their own on the final candidate.
SM-08-T03/T04 and FR-DEV-04 over the API, the TS-15 back-office chain from two scanned cartons sent through /sync to
48 base units on the Day Sales Order, and the L-VIEW-05 Day SO and Sync log smart buttons."""
from unittest.mock import patch

import odoo
from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import HttpCase, tagged

from .test_api import _ApiBase
from .test_step6 import Step6Common


@tagged('post_install', '-at_install')
class TestFinalApiGaps(_ApiBase):

    def test_sm08_deactivate_then_reactivate_forces_a_new_password(self):
        """SM-08-T03 / SM-08-T04 / FR-DST-03/04 / INT-API-G10: deactivation revokes the session (401
        ACCOUNT_DEACTIVATED, then the login is refused); after Reactivate with a new initial password the account is
        `new`: the login answers must_change_password, other calls are 403 PASSWORD_CHANGE_REQUIRED until the change,
        and the token from before deactivation never works again."""
        self.activate(self.d1)
        status, body = self.login()
        self.assertEqual(status, 200, body)
        old = body['data']['token']
        self.d1.with_user(self.adm_um).action_deactivate()
        self.assertEqual(self.call('GET', '/me', token=old, device='UID-A')[1]['error']['code'], 'ACCOUNT_DEACTIVATED')
        self.assertEqual(self.login()[0], 401)
        action = self.d1.with_user(self.adm_um).action_reactivate()
        wizard = self.env['dist.distributor.account.wizard'].with_user(self.adm_um).with_context(action['context']).create(
            {'password': 'Reset9pass'})
        wizard.action_reactivate()
        self.assertEqual(self.d1.account_state, 'new')
        self.assertEqual(self.login()[0], 401)                          # the previous password no longer works
        status, body = self.login(password='Reset9pass')
        self.assertEqual((status, body['data']['must_change_password']), (200, True), body)
        token = body['data']['token']
        status, body = self.sync(token, 'UID-A', [self.sale(1)])
        self.assertEqual((status, body['error']['code']), (403, 'PASSWORD_CHANGE_REQUIRED'))
        self.assertEqual(self.call('GET', '/me', token=old, device='UID-A')[0], 401)
        status, body = self.call('POST', '/auth/change_password', {'old_password': 'Reset9pass', 'new_password': 'Fresh9pass'},
                                 token, 'UID-A')
        self.assertEqual(status, 200, body)
        status, body = self.sync(body['data']['token'], 'UID-A', [self.sale(1)])
        self.assertEqual((status, body['data']['results'][0]['status']), (200, 'accepted'), body)

    def test_nfr_l10n_02_api_dates_in_utc(self):
        """NFR-L10N-02 / INT-API-G6: the API reads and returns UTC timestamps ('Z'); Odoo stores them as UTC (naive),
        and the back office shows them in the user's timezone (standard datetime fields)."""
        token = self.api_token(self.d1, self.dev_a)
        item = self.sale(1, date='2026-11-25T08:30:00Z')
        result = self.sync(token, 'UID-A', [item])[1]['data']['results'][0]
        invoice = self.env['dist.pre.invoice'].browse(result['server_id'])
        self.assertEqual(fields.Datetime.to_string(invoice.date_sale), '2026-11-25 08:30:00')
        doc = self.call('GET', '/my_documents', token=token, device='UID-A',
                        params={'business_day_id': self.bd.id})[1]['data']['pre_invoices'][0]
        self.assertEqual(doc['date_sale'], '2026-11-25T08:30:00Z')
        shown = fields.Datetime.context_timestamp(invoice.with_context(tz='Asia/Damascus'), invoice.date_sale)
        self.assertEqual(shown.strftime('%H:%M'), '11:30')

    def test_fr_dev_04_unblocked_device_must_log_in_again(self):
        """FR-DEV-04 / SM-09-T05: after Unblock the device holds no valid token (the old one answers 401); the next
        login on it issues a new token that works."""
        token = self.api_token(self.d1, self.dev_a)
        self.dev_a.with_user(self.adm)._dist_block('found again')
        self.dev_a.with_user(self.adm).action_unblock()
        self.assertEqual(self.dev_a.state, 'approved')
        status, body = self.call('GET', '/me', token=token, device='UID-A')
        self.assertEqual(status, 401, body)
        status, body = self.login()
        self.assertEqual(status, 200, body)
        self.assertEqual(self.call('GET', '/me', token=body['data']['token'], device='UID-A')[0], 200)


@tagged('post_install', '-at_install')
class TestFinalTs15Chain(Step6Common, HttpCase):
    """The Step 6 fixture and helpers, called over the real HTTP routes with the API test helpers."""
    call, sync, sale, activate, api_token = _ApiBase.call, _ApiBase.sync, _ApiBase.sale, _ApiBase.activate, _ApiBase.api_token

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.startClassPatcher(patch.dict(odoo.tools.config.options, {'proxy_mode': True}))

    def setUp(self):
        super().setUp()
        self.authenticate(None, None)

    def test_ts15_two_cartons_through_sync_to_48_units_on_the_day_so(self):
        """TS-15 back-office chain (FR-APP-SAL-02 server side, SDD-05, FR-SO-02): the catalog gives Carton 24 with
        barcode C24; two cartons are sent through /sync at the catalog base price; the line stores 48 base units; the
        sold transfer moves 48 units; after Start closing and Stock done the Day SO line holds 48 base units at the
        base price. (The camera scan is the app, checked on a phone.)"""
        token = self.api_token(self.d1, self.dev_a)
        self.carton.barcode = 'C24'
        self.env['stock.quant']._update_available_quantity(self.prod_b, self.v1.location_id, 48)   # FIXTURE-ONLY stock
        status, body = self.call('GET', '/catalog', token=token, device='UID-A', params={'ids': str(self.prod_b.id)})
        row = body['data']['items'][0]
        self.assertEqual([(p['id'], p['qty']) for p in row['packagings'] if p['barcode'] == 'C24'], [(self.carton.id, 24.0)])
        item = self.sale(1)
        item['lines'] = [{'product_id': self.prod_b.id, 'packaging_id': self.carton.id, 'qty_entered': 2,
                          'price_unit_base': row['price']}]
        result = self.sync(token, 'UID-A', [item])[1]['data']['results'][0]
        self.assertEqual(result['status'], 'accepted', result)
        invoice = self.env['dist.pre.invoice'].browse(result['server_id'])
        self.assertEqual((invoice.line_ids.qty_entered, invoice.line_ids.qty_base), (2.0, 48.0))
        day = invoice.distributor_day_id
        self._clear(day)
        sold = day._dist_sold_picking()
        self.assertEqual(sum(sold.move_ids.filtered(lambda m: m.product_id == self.prod_b).mapped('quantity')), 48.0)
        self._create_day_so()
        line = day.sale_order_id.order_line.filtered(lambda l: l.product_id == self.prod_b)
        self.assertEqual(line.product_uom_qty, 48.0)
        self.assertAlmostEqual(line.price_unit, row['price'])
        self.assertAlmostEqual(line.price_subtotal + line.price_tax, invoice.line_ids.price_subtotal)


@tagged('post_install', '-at_install')
class TestFinalDayButtons(Step6Common):

    def test_l_view_05_day_so_and_sync_log_buttons(self):
        """L-VIEW-05 smart buttons Day SO and Sync log: the Sync log button is rendered for the sync-log readers (SUP,
        WHK, AUD; ADM through SUP), not for CSH or ACC, and lists this distributor's rows of this Business Day only;
        the Day SO button opens the day's Day Sales Order and is refused before there is one."""
        for user, shown in ((self.sup, True), (self.whk, True), (self.aud, True), (self.adm, True), (self.csh, False),
                            (self.acc, False)):
            arch = self.env['dist.distributor.day'].with_user(user).get_view(
                self.env.ref('dist_van_sales.view_dist_distributor_day_form').id, 'form')['arch']
            self.assertEqual('action_open_day_sync_log' in arch, shown, user.login)
            self.assertIn('action_open_day_sale_order', arch, user.login)
        Log = self.env['dist.sync.log'].sudo()
        mine = Log._se26_write(self.dev_a, self.d1, {'type': 'pre_invoice', 'client_uuid': 'btn-1'}, 'rejected',
                               'DAY_LOCKED', 'closed', self.bd)
        Log._se26_write(self.dev_c, self.d2, {'type': 'pre_invoice', 'client_uuid': 'btn-2'}, 'rejected', 'DAY_LOCKED',
                        'closed', self.bd)
        action = self.day.with_user(self.sup).action_open_day_sync_log()
        self.assertEqual(self.env['dist.sync.log'].with_user(self.sup).search(action['domain']), mine)
        with self.assertRaisesRegex(UserError, 'no Day Sales Order yet'):
            self.day.with_user(self.sup).action_open_day_sale_order()
        self._sale(1)
        self._clear()
        self._create_day_so()
        action = self.day.with_user(self.sup).action_open_day_sale_order()
        self.assertEqual((action['res_model'], action['res_id']), ('sale.order', self.day.sale_order_id.id))
        self.assertTrue(self.env['sale.order'].with_user(self.sup).browse(action['res_id']).read(['name']))


from odoo.exceptions import AccessError  # noqa: E402
from odoo.tests import new_test_user  # noqa: E402

from .test_corrections import CorrectionsCommon  # noqa: E402
from .test_step5 import ENABLED, Step5Common  # noqa: E402


@tagged('post_install', '-at_install')
class TestFinalCorrectionGuards(CorrectionsCommon):
    """W-06 confirm guards (FR-COR-01 … 05, BR-05): each refusal creates nothing and leaves the closed day unchanged."""

    def _refused(self, wizard, exc, pattern):
        wizard.flush_recordset()            # as its user: the type selection depends on the user (§8.5)
        before = self._snapshot()
        counts = [self.env[m].search_count([('dist_correction_of_day_id', '=', self.closed.id)])
                  for m in ('sale.order', 'stock.picking', 'stock.scrap', 'account.move', 'stock.move')]
        with self.assertRaisesRegex(exc, pattern), self.env.cr.savepoint():
            wizard.action_confirm()
        self.assertEqual(self._snapshot(), before)
        self.assertEqual([self.env[m].search_count([('dist_correction_of_day_id', '=', self.closed.id)])
                          for m in ('sale.order', 'stock.picking', 'stock.scrap', 'account.move', 'stock.move')], counts)

    def test_confirm_guards(self):
        self._refused(self._wizard(self.sup), UserError, 'Choose the type of correction')
        forged = self._wizard(self.sup)
        forged.flush_recordset()
        self.env.cr.execute("UPDATE dist_correction_wizard SET correction_type = 'credit_note' WHERE id = %s", [forged.id])
        forged.invalidate_recordset()                                               # FIXTURE-ONLY: a type SUP is not offered
        self._refused(forged, AccessError, 'The correction type "Credit note" needs: an Accountant')
        self._refused(self._wizard(self.sup, 'extra_so'), UserError, 'Choose the warehouse of the extra sales order')
        other = self._wizard(self.adm_c1c2, 'extra_so')
        other.flush_recordset()
        self.env.cr.execute('UPDATE dist_correction_wizard SET warehouse_id = %s WHERE id = %s', [self.wh3.id, other.id])
        other.invalidate_recordset()                                                # FIXTURE-ONLY: a warehouse of C2
        self._refused(other.with_user(self.adm_c1c2), UserError, 'must belong to the company of the Business Day')
        self._refused(self._wizard(self.acc, 'credit_note'), UserError, 'Choose a posted invoice of a Day Sales Order')
        stock = self.wh1.lot_stock_id
        self._refused(self._wizard(self.sup, 'transfer', warehouse_id=self.wh1.id, location_id=stock.id,
                                   location_dest_id=stock.id), UserError, 'two different locations')
        self._refused(self._wizard(self.sup, 'scrap', warehouse_id=self.wh1.id, location_id=stock.id,
                                   product_id=self.prod_a.id, quantity=0), UserError, 'positive quantity')
        self._refused(self._wizard(self.sup, 'scrap', warehouse_id=self.wh1.id, location_id=self.wh1.view_location_id.id,
                                   product_id=self.prod_a.id, quantity=1), UserError, 'must be an internal location')
        self._refused(self._wizard(self.whk, 'van_count'), UserError, 'Choose the vehicle')
        self._refused(self._wizard(self.acc, 'money'), UserError, 'miscellaneous journal of the company and give the reason')
        manager = new_test_user(self.env, login='dist_whk_mgr_g', groups='dist_van_sales.group_dist_keeper,stock.group_stock_manager')
        manager.dist_allowed_warehouse_ids = [(6, 0, self.wh1.ids)]
        self._refused(self._wizard(manager, 'warehouse_count', warehouse_id=self.wh1.id), UserError,
                      'Choose the warehouse and the counted location')
        self._refused(self._wizard(manager, 'warehouse_count', warehouse_id=self.wh1.id, location_id=self.wh1.view_location_id.id),
                      UserError, 'must be an internal location')
        self._refused(self._wizard(manager, 'warehouse_count', warehouse_id=self.wh1.id, location_id=stock.id), UserError,
                      'Nothing is counted')

    def test_hosting_day_closed_before_confirm(self):
        """FR-COR-02 / DEC-105: the hosting BD is re-checked under its lock at confirm: closed meanwhile → refused."""
        wizard = self._wizard(self.sup, 'extra_so', warehouse_id=self.wh1.id)
        wizard.flush_recordset()
        self.hosting._dist_system().write({'state': 'closed'})                       # FIXTURE-ONLY: closed meanwhile
        self._refused(wizard, UserError, 'hosting Business Day must be an open Business Day')


@tagged('post_install', '-at_install')
class TestFinalPaymentGuards(Step5Common):
    """FR-CSH / FR-COL-03/04, BR-26, SDD-10, Q-S5-05/06 posting guards that had no test: two payments of one day in
    one posting, a later collection posted on an Open day or a closed Business Day, a collection already registered or
    from another Business Day. Each refusal posts nothing and changes no pre-invoice or collection."""

    def setUp(self):
        super().setUp()
        ENABLED.start()
        self.addCleanup(ENABLED.stop)

    def _post_refused(self, payments, pattern):
        invoices = self.env['dist.pre.invoice'].search([('distributor_day_id', '=', self.day.id)])
        cols = self.env['dist.collection'].search([('distributor_day_id', '=', self.day.id)])
        before = ([i.state for i in invoices], [(c.state, c.payment_id.id) for c in cols])
        with self.assertRaisesRegex(UserError, pattern), self.env.cr.savepoint():
            payments.with_user(self.csh).action_post()
        self.env.invalidate_all()
        self.assertEqual(set(payments.mapped('state')), {'draft'})
        self.assertEqual(([i.state for i in invoices], [(c.state, c.payment_id.id) for c in cols]), before)

    def test_two_handovers_in_one_posting(self):
        self._sale(1, paid=self.price_a)
        self._close_day()
        first, second = self._payment(), self._payment()
        self._post_refused(first | second, 'Only one cash handover can be posted')

    def _collected_day(self):
        inv = self._sale(2)
        col = self._collect(inv, 1.0)
        return inv, col

    def test_later_collection_posted_on_an_open_day(self):
        _inv, col = self._collected_day()
        pay = self._payment('later_collection', amount=1.0, collections=col, button=False)
        self._post_refused(pay, 'can be registered after closing has started')

    def test_two_later_collection_payments_in_one_posting(self):
        _inv, col = self._collected_day()
        self._close_day()
        first = self._payment('later_collection', amount=1.0, collections=col)
        second = self._payment('later_collection', amount=1.0, collections=col)
        self._post_refused(first | second, 'Only one later-collection payment can be posted')

    def test_later_collection_on_a_closed_business_day(self):
        _inv, col = self._collected_day()
        self._close_day()
        pay = self._payment('later_collection', amount=1.0, collections=col)
        self.bd._dist_system().write({'state': 'closed'})                            # FIXTURE-ONLY: defence in depth
        self._post_refused(pay, 'is closed; use a correction document')

    def test_collection_already_registered(self):
        _inv, col = self._collected_day()
        self._close_day()
        pay = self._payment('later_collection', amount=1.0, collections=col)
        col._dist_system().write({'state': 'registered'})                            # FIXTURE-ONLY: registered elsewhere
        self._post_refused(pay, 'is already registered on')


@tagged('post_install', '-at_install')
class TestFinalImmutabilityGuards(Step6Common):
    """Closed-day and record immutability guards that had no test: pre-invoice lines (FR-SAL-01, BR-33), collection
    cancel (SM-05-T04, FR-COL-06), scraps on a posted distributor-day (FR-STK, BR-05), moves added to a sold transfer
    (DEC-095), and Close on a Business Day that is no longer open (SM-01)."""

    def test_pre_invoice_lines_are_system_only(self):
        inv = self._sale(1)
        Line = self.env['dist.pre.invoice.line'].with_user(self.adm)
        with self.assertRaisesRegex(UserError, 'created only by the app synchronisation'):
            Line.create({'pre_invoice_id': inv.id, 'product_id': self.prod_a.id, 'qty_entered': 1,
                         'price_unit_base': self.price_a})
        with self.assertRaisesRegex(UserError, 'read-only'):
            inv.line_ids.with_user(self.adm).write({'qty_entered': 5})
        with self.assertRaisesRegex(UserError, 'cannot be deleted'):
            inv.line_ids.with_user(self.adm).unlink()
        self.assertEqual((inv.line_ids.qty_entered, len(inv.line_ids)), (1.0, 1))

    def test_collection_cancel_guards(self):
        inv = self._sale(2)
        col = self._collect(inv, 1.0)
        due = inv.amount_due
        archived = self.cancel_reason.copy({'name': 'Old reason', 'code': 'OLDR'})
        archived.active = False
        with self.assertRaisesRegex(UserError, 'Choose an active cancellation reason'), self.env.cr.savepoint():
            col.with_user(self.sup)._dist_cancel(archived, 'x')
        col.with_user(self.sup)._dist_cancel(self.cancel_reason, 'wrong amount')
        self.assertEqual((col.state, inv.amount_due), ('cancelled', due + 1.0))
        with self.assertRaisesRegex(UserError, 'Only a synced collection can be cancelled'):
            col.with_user(self.sup)._dist_cancel(self.cancel_reason, 'again')
        self.assertEqual(inv.amount_due, due + 1.0)                                 # restored once

    def test_no_new_scrap_on_a_posted_day(self):
        self._sale(1)
        self._clear()
        self._create_day_so()
        self.assertEqual(self.day.state, 'posted')
        self.env['stock.quant']._update_available_quantity(self.prod_a, self.v1.location_id, 1)   # FIXTURE-ONLY stock
        with self.assertRaisesRegex(UserError, 'does not accept new scraps'):
            self.env['stock.scrap'].with_user(self.whk).create({
                'product_id': self.prod_a.id, 'scrap_qty': 1, 'location_id': self.v1.location_id.id,
                'dist_distributor_day_id': self.day.id})

    def test_no_move_added_to_a_sold_transfer(self):
        self._sale(1)
        self.day.with_user(self.whk).action_start_closing()
        sold = self._sold()
        other = self.env['stock.move'].create({
            'name': 'other', 'product_id': self.prod_b.id, 'product_uom_qty': 1, 'product_uom': self.prod_b.uom_id.id,
            'location_id': self.wh1.lot_stock_id.id, 'location_dest_id': self.wh1.lot_stock_id.id})
        with self.assertRaisesRegex(UserError, 'Lines cannot be added to a sold transfer'):
            other.with_user(self.whk).write({'picking_id': sold.id})
        self.assertEqual(sold.move_ids.product_id, self.prod_a)

    def test_close_refused_when_the_business_day_is_not_open(self):
        self.bd._dist_system().write({'state': 'closed'})                           # FIXTURE-ONLY: closed by another request
        with self.assertRaisesRegex(UserError, r'Only an open Business Day can be closed \(.* is Closed\)'):
            self.bd.with_user(self.sup).action_close()


@tagged('post_install', '-at_install')
class TestFinalStaticConformance(Step6Common):
    """Remaining static / scope rows: OOS-12, OOS-22, OOS-32 by absence; L-NOTE-03-385 shared counter; NFR-MNT-02
    controllers only parse and serialize."""

    def test_out_of_scope_items_12_22_32(self):
        import re
        from odoo.addons.dist_van_sales.models.dist_api import TYPE_ORDER
        models = [m for m in self.env.registry if m.startswith('dist.')]
        with self.subTest('OOS-12 retailer returns in the app'):
            self.assertEqual(set(TYPE_ORDER), {'retailer', 'pre_invoice', 'pre_invoice_cancel', 'collection'})
            self.assertFalse([m for m in models if re.search(r'return', m)])
        with self.subTest('OOS-22 payments in a second currency'):
            # distribution payments are refused outside the pricelist currency (SM-10-G1, BR-30); no second currency field
            fields_ = {f for m in models for f in self.env[m]._fields}
            self.assertFalse([f for f in fields_ if re.search(r'second_currency|currency2|alt_currency', f)])
            self.assertIn('Distribution payments must be in the distribution pricelist currency',
                          open(__import__('odoo.addons.dist_van_sales.models.account_payment', fromlist=['x']).__file__,
                               encoding='utf-8').read())
        with self.subTest('OOS-32 multi-company features beyond standard isolation'):
            fields_ = {f for m in models for f in self.env[m]._fields}
            self.assertFalse([f for f in fields_ if re.search(r'inter_?company|intercompany', f)])
            self.assertFalse([m for m in models if re.search(r'inter_?company', m)])

    def test_l_note_03_385_counter_shared_by_distributors(self):
        """L-NOTE-03-385: one pre-invoice counter for all distributors; the distributor code only prefixes the name."""
        first = self._sale(1)
        _day2, second = self._day2(1)
        n1, n2 = (int(i.name.rsplit('/', 1)[1]) for i in (first, second))
        self.assertEqual(n2, n1 + 1, (first.name, second.name))
        self.assertNotEqual(first.name.split('/')[1], second.name.split('/')[1])

    def test_nfr_mnt_02_controllers_only_parse_and_serialize(self):
        """NFR-MNT-02: the API controller reaches only the dist.api service (plus the minimum-version parameter and the
        language list for parsing); it never creates, writes or deletes records itself."""
        import re
        import odoo.addons.dist_van_sales.controllers.api as api
        source = open(api.__file__, encoding='utf-8').read()
        self.assertEqual(set(re.findall(r"request\.env\['([a-z_.]+)'\]", source)), {'dist.api', 'ir.config_parameter', 'res.lang'})
        self.assertFalse(re.search(r'\.(create|write|unlink)\(', source))

    def test_nfr_use_02_blocking_records_named(self):
        """NFR-USE-02: guards that are blocked by another record name it (vehicle of a distributor; the approved device
        that prevents an Unblock)."""
        with self.assertRaisesRegex(UserError, '%s.*%s' % (self.d1.name, self.v1.name)):
            self.d1.with_user(self.adm_um).write({'active': False})
        self.dev_a.with_user(self.adm)._dist_block('lost')
        second = self.env['dist.device'].sudo().create({'distributor_id': self.d1.id, 'device_uid': 'UID-SECOND'})
        second._dist_system().write({'state': 'approved'})
        with self.assertRaisesRegex(UserError, 'UID-SECOND'):
            self.dev_a.with_user(self.adm).action_unblock()

    def test_asm_02_only_storable_products_are_sold(self):
        """ASM-02 / BR-23 / INT-API-12: a non-storable product cannot carry "Sold by distributors", and a /sync line
        for one is refused with PRODUCT_NOT_ALLOWED; nothing is stored."""
        from odoo.exceptions import ValidationError
        from odoo.addons.dist_van_sales.models.dist_pre_invoice import DistSyncError
        with self.assertRaisesRegex(ValidationError, 'Only storable products can be sold by distributors'):
            self.env['product.product'].create({'name': 'Dist consumable', 'type': 'consu',
                                                'dist_sold_by_distributors': True, 'company_id': self.c1.id})
        consumable = self.env['product.product'].create({'name': 'Dist consumable', 'type': 'consu', 'company_id': self.c1.id})
        before = self.env['dist.pre.invoice'].search_count([])
        with self.assertRaisesRegex(DistSyncError, 'PRODUCT_NOT_ALLOWED'):
            self.env['dist.pre.invoice']._dist_create_from_sync(self.day, {
                'client_uuid': 'asm02', 'retailer_id': self.rt1.id, 'date_sale': fields.Datetime.now(),
                'amount_paid_at_sale': 0.0,
                'lines': [{'product_id': consumable.id, 'qty_entered': 1, 'price_unit_base': 1.0}]})
        self.assertEqual(self.env['dist.pre.invoice'].search_count([]), before)
