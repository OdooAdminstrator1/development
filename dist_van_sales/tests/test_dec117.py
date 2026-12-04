"""DEC-117 over the real HTTP routes: P-115-02 strict price precision (INT-API-12 / INT-API-16 ``error_field``),
B-1 ``retailer_id`` on the caller's own collections (INT-API-19), B-4 phone recovery with the original UUIDs
(FR-DEV-05) and B-5 the deferred revoke of an old token after an offline sign-out (INT-API-04, FR-APP-AUTH-08)."""
import uuid

from odoo.tests import tagged

from .test_api import _ApiBase


@tagged('post_install', '-at_install')
class TestDec117Api(_ApiBase):

    def setUp(self):
        super().setUp()
        self.token = self.api_token(self.d1, self.dev_a)
        self.currency = self.c1.dist_pricelist_id.currency_id or self.c1.currency_id

    def s(self, *items, token=None, device='UID-A'):
        status, body = self.sync(token or self.token, device, list(items))
        self.assertEqual(status, 200, body)
        return body['data']['results']

    def _available(self):
        self.env.invalidate_all()
        return self.v1._dist_available_for_sale().get(self.prod_a, 0.0)

    def _device(self, distributor, uid):
        device = self.env['dist.device'].sudo().create({'distributor_id': distributor.id, 'device_uid': uid})
        device._dist_system().write({'state': 'approved'})
        return device

    # ------------------------------------------------------------------ P-115-02
    def test_p115_02_price_with_more_decimals_is_rejected_with_its_field(self):
        """INT-API-12 / INT-API-16 / FR-APP-SYNC-04 (DEC-117 P-115-02): a line price with more decimals than the
        currency is rejected as INVALID_LINE on lines[1].price_unit_base with an actionable message, nothing is stored
        or rounded, the sync log keeps the rejection, and a resend of the same queued sale is rejected the same way."""
        bad = self.price_a + self.currency.rounding / 10
        item = self.sale(1)
        item['lines'].append({'product_id': self.prod_a.id, 'packaging_id': None, 'qty_entered': 1, 'price_unit_base': bad})
        before = self._available()
        for attempt in (1, 2):
            result = self.s(item)[0]
            self.assertEqual((result['status'], result['error_code'], result['error_field'], result['server_id']),
                             ('rejected', 'INVALID_LINE', 'lines[1].price_unit_base', None), result)
            self.assertIn('Line 2', result['error_message'])
            self.assertIn(self.currency.name, result['error_message'])
            logs = self.env['dist.sync.log'].sudo().search([('client_uuid', '=', item['client_uuid'])])
            self.assertEqual(len(logs), attempt)
            self.assertEqual(set(logs.mapped('result')), {'rejected'})
            self.assertEqual(set(logs.mapped('error_code')), {'INVALID_LINE'})
        self.assertFalse(self.env['dist.pre.invoice'].search([('client_uuid', '=', item['client_uuid'])]))
        self.assertEqual(self._available(), before)
        # every result carries error_field, null when the item is accepted
        ok = self.s(self.sale(1))[0]
        self.assertEqual((ok['status'], ok['error_field']), ('accepted', None))
        self.assertIn('error_field', ok)

    def test_p115_02_valid_price_mismatch_still_flagged(self):
        """FR-SAL-05 / BR-33 kept (DEC-117): a currency-valid price that differs from the pricelist is accepted and
        flagged; the catalog price is accepted unflagged."""
        other = self.price_a + self.currency.rounding
        flagged, plain = self.sale(1), self.sale(1)
        flagged['lines'][0]['price_unit_base'] = other
        results = self.s(flagged, plain)
        self.assertEqual([r['status'] for r in results], ['accepted', 'accepted'])
        PreInvoice = self.env['dist.pre.invoice']
        self.assertTrue(PreInvoice.browse(results[0]['server_id']).price_mismatch)
        self.assertFalse(PreInvoice.browse(results[1]['server_id']).price_mismatch)
        self.assertEqual(PreInvoice.browse(results[0]['server_id']).line_ids.price_unit_base, other)

    def test_p115_02_retry_of_an_accepted_sale_is_a_duplicate(self):
        """BR-11 / NFR-REL-01 (DEC-117): a retry of an accepted sale answers duplicate before any validation; van
        stock, the paid amount and the records are not applied again."""
        item = self.sale(2)
        item['amount_paid_at_sale'] = self.price_a
        first = self.s(item)[0]
        self.assertEqual(first['status'], 'accepted', first)
        invoice = self.env['dist.pre.invoice'].browse(first['server_id'])
        day = invoice.distributor_day_id
        state = (self._available(), self.env['dist.pre.invoice'].search_count([('distributor_day_id', '=', day.id)]),
                 sum(day.pre_invoice_ids.mapped('amount_paid_at_sale')), invoice.amount_due)
        for _attempt in range(2):
            again = self.s(item)[0]
            self.assertEqual((again['status'], again['server_id'], again['name']), ('duplicate', invoice.id, invoice.name))
        day.invalidate_recordset()
        invoice.invalidate_recordset()
        self.assertEqual((self._available(), self.env['dist.pre.invoice'].search_count([('distributor_day_id', '=', day.id)]),
                          sum(day.pre_invoice_ids.mapped('amount_paid_at_sale')), invoice.amount_due), state)

    # ------------------------------------------------------------------ B-1
    def _docs(self, token, device):
        status, body = self.call('GET', '/my_documents', token=token, device=device, params={'business_day_id': self.bd.id})
        self.assertEqual(status, 200, body)
        return body['data']

    def test_b1_collection_retailer_fresh_download_scope_and_merge(self):
        """INT-API-19 (DEC-117 B-1, C-1): on a fresh download each own collection carries its pre-invoice's retailer
        when the caller can read it now, else null; another seller's invoice id, name and client UUID stay hidden; a
        retailer that leaves the caller's region gives null; after a merge the id is the target."""
        sale = self.sale(3)
        self.s(sale)
        invoice = self.env['dist.pre.invoice'].search([('client_uuid', '=', sale['client_uuid'])])
        token3 = self.api_token(self.d3, self._device(self.d3, 'UID-D3'))
        cross = {'type': 'collection', 'client_uuid': str(uuid.uuid4()), 'business_day_id': self.bd.id,
                 'debt_ref': invoice.dist_debt_ref, 'amount': 1.0, 'date_collected': '2026-11-25T10:00:00Z'}
        own = {'type': 'collection', 'client_uuid': str(uuid.uuid4()), 'business_day_id': self.bd.id,
               'pre_invoice_client_uuid': sale['client_uuid'], 'amount': 1.0, 'date_collected': '2026-11-25T10:05:00Z'}
        self.assertEqual(self.s(cross, token=token3, device='UID-D3')[0]['status'], 'accepted')
        self.assertEqual(self.s(own)[0]['status'], 'accepted')
        row3 = self._docs(token3, 'UID-D3')['collections'][0]
        self.assertEqual((row3['retailer_id'], row3['pre_invoice_id'], row3['pre_invoice_client_uuid']), (self.rt1.id, None, None))
        self.assertEqual(set(row3), {'id', 'name', 'client_uuid', 'business_day_id', 'amount', 'date_collected', 'state',
                                     'lat', 'lng', 'gps_accuracy', 'pre_invoice_ref', 'retailer_id', 'pre_invoice_id',
                                     'pre_invoice_client_uuid'})
        self.assertNotIn(invoice.name, str(self._docs(token3, 'UID-D3')))
        row1 = self._docs(self.token, 'UID-A')['collections'][0]
        self.assertEqual((row1['retailer_id'], row1['pre_invoice_id']), (self.rt1.id, invoice.id))
        # the retailer leaves the region of both distributors: null for both, nothing else changes
        self.rt1._dist_system().write({'region_id': self.r2.id})       # FIXTURE-ONLY: region change outside the wizard
        self.env.invalidate_all()
        self.assertIsNone(self._docs(token3, 'UID-D3')['collections'][0]['retailer_id'])
        row1 = self._docs(self.token, 'UID-A')['collections'][0]
        self.assertEqual((row1['retailer_id'], row1['pre_invoice_id']), (None, invoice.id))
        self.rt1._dist_system().write({'region_id': self.r1.id})
        # merge: d1's own proposal in R1, sold and collected, then merged into rt1 by the supervisor
        self.rt_ta._dist_system().write({'region_id': self.r1.id})
        proposal_sale = self.sale(1, retailer=self.rt_ta)
        self.assertEqual(self.s(proposal_sale)[0]['status'], 'accepted')
        col = dict(own, client_uuid=str(uuid.uuid4()), pre_invoice_client_uuid=proposal_sale['client_uuid'], amount=0.5)
        self.assertEqual(self.s(col)[0]['status'], 'accepted')
        by_uuid = {r['client_uuid']: r for r in self._docs(self.token, 'UID-A')['collections']}
        self.assertEqual(by_uuid[col['client_uuid']]['retailer_id'], self.rt_ta.id)
        action = self.rt_ta.with_user(self.sup).action_reject()
        self.env['dist.retailer.reject.wizard'].with_user(self.sup).with_context(**action['context']).create(
            {'mode': 'merge', 'target_id': self.rt1.id}).action_confirm()
        self.env.invalidate_all()
        by_uuid = {r['client_uuid']: r for r in self._docs(self.token, 'UID-A')['collections']}
        self.assertEqual(by_uuid[col['client_uuid']]['retailer_id'], self.rt1.id)

    # ------------------------------------------------------------------ B-5
    def test_b5_deferred_revoke_after_offline_sign_out(self):
        """INT-API-04 / FR-APP-AUTH-08 (DEC-117 B-5): after an offline sign-out the old token still works until the
        deferred logout revokes it; another account cannot use this phone meanwhile (DEVICE_IN_USE) and its attempt
        changes nothing; the revoke ends only the old session; a second revoke answers 401 (already invalid)."""
        self.activate(self.d1)
        status, body = self.login()
        self.assertEqual(status, 200, body)
        old = body['data']['token']                      # signed out offline: the app keeps it only to revoke it
        self.activate(self.d3)
        self.assertEqual(self.login('dist_d3')[1]['error']['code'], 'DEVICE_IN_USE')
        self.assertEqual(self.call('GET', '/me', token=old, device='UID-A')[0], 200)
        status, body = self.call('POST', '/auth/logout', {}, token=old, device='UID-A')
        self.assertEqual((status, body['data']['ok']), (200, True))
        status, body = self.call('POST', '/auth/logout', {}, token=old, device='UID-A')
        self.assertEqual((status, body['error']['code']), (401, 'TOKEN_REVOKED'))

    def test_b5_revoke_after_another_account_signed_in_on_the_phone(self):
        """FR-APP-AUTH-08 (DEC-117 B-5): d1 signs out offline; the phone is blocked, released and d3 signs in on it
        before the revoke runs. The old token answers 401 (already invalid, so the app deletes it) and d3's session on
        the same phone stays valid."""
        self.activate(self.d1)
        old = self.login()[1]['data']['token']
        self._block(self.dev_a)
        self._release(self.dev_a)
        self.activate(self.d3)
        status, body = self.login('dist_d3')
        self.assertEqual(status, 200, body)                         # d3 has no device record yet: approved at once
        new = body['data']['token']
        status, body = self.call('POST', '/auth/logout', {}, token=old, device='UID-A')
        self.assertEqual(status, 401)
        self.assertIn(body['error']['code'], ('TOKEN_INVALID', 'DEVICE_BLOCKED', 'ACCOUNT_DEACTIVATED', 'TOKEN_REVOKED'))
        status, body = self.call('GET', '/me', token=new, device='UID-A')
        self.assertEqual((status, body['data']['distributor']['id']), (200, self.d3.id))

    # ------------------------------------------------------------------ B-4
    def test_b4_recovery_returns_the_phone_and_sends_the_original_uuids(self):
        """FR-DEV-05 recovery (DEC-117 B-4): d1's phone is released with work left and taken by d3; it is returned to
        d1 through the normal block, release and approval; d1's outbox is sent with its original UUIDs: the item
        accepted before the handover answers duplicate, the unsent ones are accepted once."""
        sent, unsent = self.sale(1), [self.sale(1), self.sale(1)]
        self.assertEqual(self.s(sent)[0]['status'], 'accepted')
        self._block(self.dev_a)
        self._release(self.dev_a)                       # work left: the logged override (FR-DEV-05)
        self.activate(self.d3)
        status, body = self.login('dist_d3')
        self.assertEqual(status, 200, body)
        d3_phone = self.env['dist.device'].sudo().search([('device_uid', '=', 'UID-A')])
        self.assertEqual(d3_phone.distributor_id, self.d3)
        # recovery: the normal process returns the phone to d1
        self._block(d3_phone)
        self._release(d3_phone)
        self.activate(self.d1)
        status, body = self.login()
        self.assertEqual((status, body['error']['code']), (403, 'DEVICE_PENDING_APPROVAL'))
        pending = self.env['dist.device'].sudo().search([('device_uid', '=', 'UID-A')])
        self.assertEqual((pending.distributor_id, pending.state), (self.d1, 'pending'))
        pending.with_user(self.adm).action_approve()
        token = self.login()[1]['data']['token']
        results = self.s(sent, *unsent, token=token)
        self.assertEqual([r['status'] for r in results], ['duplicate', 'accepted', 'accepted'])
        again = self.s(sent, *unsent, token=token)
        self.assertEqual([r['status'] for r in again], ['duplicate'] * 3)
        invoices = self.env['dist.pre.invoice'].search([('client_uuid', 'in', [i['client_uuid'] for i in [sent] + unsent])])
        self.assertEqual((len(invoices), set(invoices.mapped('distributor_id'))), (3, {self.d1}))

    def test_b4_planned_handover_with_a_fresh_zero_count(self):
        """FR-DEV-05 planned handover (DEC-117 B-4 a): the previous distributor syncs and reports 0 unsent; ADM sees the
        fresh zero count and releases without an override."""
        status, _body = self.call('POST', '/heartbeat', {'unsynced_count': 0, 'app_version': '1.0.0'}, self.token, 'UID-A')
        self.assertEqual(status, 200)
        self.dev_a.invalidate_recordset()
        self.assertEqual(self.dev_a.unsynced_count, 0)
        self.assertTrue(self.dev_a.unsynced_reported_on)
        self._block(self.dev_a)
        self.dev_a.with_user(self.adm)._dist_release()
        self.assertEqual(self.dev_a.released_device_uid, 'UID-A')
        self.assertNotIn('override', self.dev_a.message_ids[0].body)

    # ------------------------------------------------------------------ device helpers (ADM, the normal actions)
    def _block(self, device):
        device.with_user(self.adm)._dist_block('handed over')

    def _release(self, device):
        device.invalidate_recordset()
        device.with_user(self.adm)._dist_release(override=device.unsynced_count > 0)


@tagged('post_install', '-at_install')
class TestStep11ApiScenarios(_ApiBase):
    """Step 11 (Part 14) rows that reach the server through the API and were not yet covered over HTTP: TS-13 (several
    open Business Days) and TS-15 (units and barcodes). The app parts (default selection on screen, scanning) are the
    mobile conversation's."""

    def setUp(self):
        super().setUp()
        self.token = self.api_token(self.d1, self.dev_a)

    def s(self, *items):
        status, body = self.sync(self.token, 'UID-A', list(items))
        self.assertEqual(status, 200, body)
        return body['data']['results']

    def get(self, path, **params):
        status, body = self.call('GET', path, token=self.token, device='UID-A', params=params)
        self.assertEqual(status, 200, body)
        return body['data']

    def test_ts13_several_open_business_days(self):
        """TS-13 / INT-API-06 / BR-04 / FR-APP-DAY-01…03: d1's BD1 day is no longer open (closing) when BD2 opens.
        /business_days lists both Open BDs, BD2 first and flagged default, with BD1's day state; d1 starts BD2 and
        sells in it; a sale sent to BD1 is DAY_LOCKED. (BD1's close guard while d1's BD1 day is not posted is
        BR-02, covered by TestBusinessDayClose.)"""
        self.assertEqual(self.s(self.sale(1))[0]['status'], 'accepted')
        day1 = self.env['dist.distributor.day'].search([('distributor_id', '=', self.d1.id), ('business_day_id', '=', self.bd.id)])
        day1.with_user(self.whk).action_start_closing()
        self.env.cr.execute('UPDATE dist_business_day SET date = date - 1 WHERE id = %s', [self.bd.id])   # FIXTURE-ONLY
        self.env.invalidate_all()
        BD = self.env['dist.business.day']
        bd2 = BD.browse(BD.with_user(self.sup).action_open_today()['res_id'])
        items = self.get('/business_days')['items']
        self.assertEqual([i['id'] for i in items][:2], [bd2.id, self.bd.id])
        by_id = {i['id']: i for i in items}
        self.assertEqual((by_id[bd2.id]['default'], by_id[bd2.id]['distributor_day']), (True, None))
        self.assertEqual((by_id[self.bd.id]['default'], by_id[self.bd.id]['distributor_day']['state']), (False, 'closing'))
        status, body = self.call('POST', '/business_days/%s/start' % bd2.id, {}, self.token, 'UID-A')
        self.assertEqual((status, body['data']['state']), (200, 'open'))
        result = self.s(self.sale(1, bd=bd2))[0]
        self.assertEqual(result['status'], 'accepted', result)
        self.assertEqual(self.env['dist.pre.invoice'].browse(result['server_id']).business_day_id, bd2)
        self.assertEqual(self.s(self.sale(1))[0]['error_code'], 'DAY_LOCKED')
        self.assertEqual(day1.state, 'closing')

    def test_ts15_carton_barcode_over_the_api(self):
        """TS-15 / INT-API-08 / INT-API-12 / INT-API-19 / SDD-05: the catalog gives the carton packaging with its
        barcode and quantity; 2 scanned cartons are sent as packaging_id + qty_entered 2 at the base price; the server
        stores 48 base units, the carton price 24 x base and the subtotal of 48 units, and /my_documents returns them."""
        self.carton.barcode = 'C24'
        self.env['stock.quant']._update_available_quantity(self.prod_b, self.v1.location_id, 48)   # FIXTURE-ONLY stock
        row = self.get('/catalog', ids=str(self.prod_b.id))['items'][0]
        packaging = [p for p in row['packagings'] if p['barcode'] == 'C24']
        self.assertEqual([(p['id'], p['qty']) for p in packaging], [(self.carton.id, 24.0)])
        item = self.sale(1)
        item['lines'] = [{'product_id': self.prod_b.id, 'packaging_id': self.carton.id, 'qty_entered': 2,
                          'price_unit_base': row['price']}]
        result = self.s(item)[0]
        self.assertEqual(result['status'], 'accepted', result)
        line = self.env['dist.pre.invoice'].browse(result['server_id']).line_ids
        self.assertEqual((line.qty_entered, line.qty_base), (2.0, 48.0))
        self.assertAlmostEqual(line.price_unit_entered, 24 * row['price'])
        self.assertAlmostEqual(line.price_subtotal, line.currency_id.round(48 * row['price']))
        doc = self.get('/my_documents', business_day_id=self.bd.id)['pre_invoices'][0]['lines'][0]
        self.assertEqual((doc['packaging_id'], doc['qty_entered'], doc['qty_base']), (self.carton.id, 2.0, 48.0))
