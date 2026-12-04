"""Step 7 mobile API through the real HTTP routes (Part 11, DEC-112, DEC-113): G-AUTH, G-READ, G-SYNC-OWN, G-CANCEL,
G-DEBT, G-DOCS and the 503 path. Every request goes through Odoo's HTTP stack (routing, ``retrying``,
``ir.http._handle_error``) with ``proxy_mode`` and ``X-Forwarded-Proto: https`` as behind the production proxy."""
import hashlib
import json
import time
import uuid
from datetime import timedelta
from unittest.mock import patch

import odoo
from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import HttpCase, tagged
from odoo.tools import mute_logger

from odoo.addons.dist_van_sales.models import dist_common
from odoo.addons.dist_van_sales.models.dist_vehicle import DistVehicle
from .common import DistOpsCommon

PATH = '/dist/api/v1'


class _ApiBase(DistOpsCommon, HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.startClassPatcher(patch.dict(odoo.tools.config.options, {'proxy_mode': True}))
        cls.cancel_reason = env['dist.cancel.reason'].create({'name': 'Retailer refused', 'code': 'REFUSED'})
        cls.price_a = cls.c1.dist_pricelist_id._get_product_price(cls.prod_a, 1.0)
        env['stock.quant']._update_available_quantity(cls.prod_a, cls.v1.location_id, 46)   # 50 in V1
        # a second distributor of region R1 with his own van (DEC-112 cross-seller tests)
        cls.v3 = env['dist.vehicle'].with_user(cls.adm).create({'name': 'Van 3', 'plate_number': 'R1-333',
                                                               'home_warehouse_id': cls.wh1.id,
                                                               'default_template_id': cls.tpl1.id})
        cls.v3.sudo()._dist_system().write({'distributor_id': cls.d3.id})
        env['stock.quant']._update_available_quantity(cls.prod_a, cls.v3.location_id, 10)

    def setUp(self):
        super().setUp()
        # an anonymous session names the database, as dbfilter does for the single-database API host; no user
        self.authenticate(None, None)

    # ------------------------------------------------------------------ HTTP helpers
    def call(self, method, path, body=None, token=None, device=None, version='1.0.0', https=True, params=None,
             lang=None):
        headers = {'Content-Type': 'application/json'}
        if https:
            headers.update({'X-Forwarded-Proto': 'https', 'X-Forwarded-Host': 'api.example.test'})
        if version:
            headers['X-App-Version'] = version
        if token:
            headers['Authorization'] = 'Bearer %s' % token
        if device:
            headers['X-Device-Id'] = device
        if lang:
            headers['Accept-Language'] = lang
        url = self.base_url() + PATH + path
        response = self.opener.request(method, url, data=json.dumps(body) if body is not None else None,
                                       headers=headers, params=params, timeout=120)
        return response.status_code, response.json()

    def login(self, login='dist_d1', password='Initial1', device='UID-A', **kw):
        return self.call('POST', '/auth/login', dict({'login': login, 'password': password, 'device_uid': device,
                                                      'device_model': 'Phone', 'os_version': '14',
                                                      'app_version': '1.0.0'}, **kw))

    def activate(self, distributor):
        distributor.sudo()._dist_system().write({'account_state': 'active', 'password_changed': True})

    def api_token(self, distributor, device):
        """A valid token for ``device`` (the login path itself is tested in TestApiAuth)."""
        self.activate(distributor)
        return self.env['dist.api']._se24_issue(device)

    def sale(self, qty=1, retailer=None, bd=None, cancelled=None, uid=None, date=None):
        item = {'type': 'pre_invoice', 'client_uuid': uid or str(uuid.uuid4()), 'business_day_id': (bd or self.bd).id,
                'retailer_id': (retailer or self.rt1).id, 'date_sale': date or '2026-11-25T08:00:00Z',
                'amount_paid_at_sale': 0.0, 'lines': [{'product_id': self.prod_a.id, 'packaging_id': None,
                                                       'qty_entered': qty, 'price_unit_base': self.price_a}]}
        if cancelled:
            item['cancelled'] = cancelled
        return item

    def sync(self, token, device, items):
        return self.call('POST', '/sync', {'items': items}, token, device)


@tagged('post_install', '-at_install')
class TestApiAuth(_ApiBase):
    """G-AUTH: INT-API-G1 … G4, G10, INT-API-01/03/04/05/18, SE-21 … SE-25, SE-33, FR-DST-03, FR-DEV-05 (DEC-113)."""

    def test_https_version_and_body(self):
        """INT-API-G2 / INT-API-G4 / INT-API-02 / INT-API-G6: plain HTTP → 403; missing or old app version → 426; malformed body → 422."""
        status, body = self.call('POST', '/auth/login', {}, https=False)
        self.assertEqual((status, body['error']['code']), (403, 'HTTPS_REQUIRED'))
        status, body = self.call('POST', '/auth/login', {'login': 'x'}, version=None)
        self.assertEqual(status, 422)                    # body is checked before the version (stage 2)
        status, body = self.call('POST', '/auth/login', {'login': 'dist_d1', 'password': 'x', 'device_uid': 'U'},
                                 version='0.9')
        self.assertEqual((status, body['error']['code']), (426, 'APP_UPDATE_REQUIRED'))
        self.assertFalse(body['ok'])
        self.assertIn('server_time', body)

    def test_login_existing_approved_device(self):
        """INT-API-01 / SE-22 / SE-24 / NFR-SEC-02 / NFR-SEC-03: token only for an approved device; only its SHA-256 is stored."""
        status, body = self.login()
        self.assertEqual(status, 200, body)
        data = body['data']
        self.assertEqual((data['device_state'], data['must_change_password'], data['distributor']['code']),
                         ('approved', True, self.d1.code))
        self.dev_a.invalidate_recordset()
        self.assertEqual(self.dev_a.sudo().token_hash, hashlib.sha256(data['token'].encode()).hexdigest())
        self.assertGreaterEqual(len(data['token']), 43)
        self.assertNotIn(data['token'], json.dumps(self.dev_a.sudo().read()[0], default=str))

    def test_login_failures_and_throttle(self):
        """INT-API-01 / SE-21 / NFR-SEC-04 (DEC-113 P-02): wrong password → 401; 5 failures in 15 min → 429 even with
        the right password; rows hold no login or password; after 15 minutes the right password works."""
        for _i in range(5):
            status, body = self.login(password='Wrong-1')
            self.assertEqual((status, body['error']['code']), (401, 'INVALID_CREDENTIALS'))
        status, body = self.login()
        self.assertEqual((status, body['error']['code']), (429, 'TOO_MANY_ATTEMPTS'))
        self.assertGreater(body['error']['details']['retry_after'], 0)
        rows = self.env['dist.login.attempt'].sudo().search([])
        self.assertEqual(len(rows), 5)
        for row in rows:
            self.assertNotIn('dist_d1', row.login_key)
            self.assertNotIn('Wrong-1', row.login_key)
        rows.write({'attempted_on': fields.Datetime.now() - timedelta(minutes=16)})
        status, body = self.login()
        self.assertEqual(status, 200, body)
        status, body = self.login(login='nobody', password='x')
        self.assertEqual((status, body['error']['code']), (401, 'INVALID_CREDENTIALS'))

    def test_login_refusals(self):
        """INT-API-01: non-distributor 401; pending device 403 without token; blocked 401; another distributor's
        phone 403 DEVICE_IN_USE (DEC-113 P-04)."""
        status, body = self.login(login='dist_sup', password='dist_sup')
        self.assertEqual((status, body['error']['code']), (401, 'INVALID_CREDENTIALS'))
        status, body = self.login(device='UID-B')
        self.assertEqual((status, body['error']['code']), (403, 'DEVICE_PENDING_APPROVAL'))
        self.assertNotIn('token', body['error']['details'])
        status, body = self.login(login='dist_d2', device='UID-A')
        self.assertEqual((status, body['error']['code']), (403, 'DEVICE_IN_USE'))
        self.dev_a.with_user(self.adm)._dist_block('lost')
        status, body = self.login()
        self.assertEqual((status, body['error']['code']), (401, 'DEVICE_BLOCKED'))

    def test_first_device_and_pending_second(self):
        """SM-09-T01 / SM-09-T02 / SE-23 / SE-31: a distributor without devices gets his first phone approved; a second phone is
        pending with a Device approval activity for the administrators."""
        status, body = self.login(login='dist_d3', device='UID-D3-1')
        self.assertEqual((status, body['data']['device_state']), (200, 'approved'))
        status, body = self.login(login='dist_d3', device='UID-D3-2')
        self.assertEqual((status, body['error']['code']), (403, 'DEVICE_PENDING_APPROVAL'))
        second = self.env['dist.device'].sudo().search([('device_uid', '=', 'UID-D3-2')])
        self.assertEqual((second.state, second.distributor_id), ('pending', self.d3))
        self.assertTrue(second.activity_ids.filtered(lambda a: a.user_id == self.adm))

    def test_ts14_device_lifecycle(self):
        """TS-14 / SM-09-T01…T04 / BR-46 / FR-DEV-03: the first login binds device A (approved); a login on B is
        pending with an ADM activity; ADM approves B → A blocked "Replaced"; ADM blocks B → 401 DEVICE_BLOCKED, and
        the last reported unsynced count is in the chatter."""
        status, body = self.login(login='dist_d3', device='TS14-A')
        token_a = body['data']['token']
        self.assertEqual((status, body['data']['device_state']), (200, 'approved'))
        status, body = self.login(login='dist_d3', device='TS14-B')
        self.assertEqual(body['error']['code'], 'DEVICE_PENDING_APPROVAL')
        dev_a = self.env['dist.device'].sudo().search([('device_uid', '=', 'TS14-A')])
        dev_b = self.env['dist.device'].sudo().search([('device_uid', '=', 'TS14-B')])
        self.assertTrue(dev_b.activity_ids.filtered(lambda a: a.user_id == self.adm))
        dev_b.with_user(self.adm).action_approve()
        self.assertEqual((dev_a.state, dev_a.block_reason), ('blocked', 'Replaced'))
        self.assertEqual(self.call('GET', '/me', token=token_a, device='TS14-A')[1]['error']['code'], 'DEVICE_BLOCKED')
        status, body = self.login(login='dist_d3', device='TS14-B')
        token_b = body['data']['token']
        self.activate(self.d3)
        self.call('POST', '/heartbeat', {'unsynced_count': 2}, token_b, 'TS14-B')
        dev_b.with_user(self.adm)._dist_block('lost')
        self.assertEqual(self.call('GET', '/me', token=token_b, device='TS14-B')[1]['error']['code'], 'DEVICE_BLOCKED')
        self.assertTrue(dev_b.message_ids.filtered(lambda m: 'lost' in (m.body or '') and '2' in (m.body or '')))

    def test_token_codes_in_order(self):
        """INT-API-G3 / SE-33 / INT-API-04 (DEC-113 P-04): TOKEN_INVALID (unknown, wrong device header) → DEVICE_BLOCKED →
        ACCOUNT_DEACTIVATED (FR-DST-03 AC as amended) → TOKEN_REVOKED (logout)."""
        token = self.api_token(self.d1, self.dev_a)
        self.assertEqual(self.call('GET', '/me', token='nope', device='UID-A')[1]['error']['code'], 'TOKEN_INVALID')
        self.assertEqual(self.call('GET', '/me', token=token, device='UID-X')[1]['error']['code'], 'TOKEN_INVALID')
        self.assertEqual(self.call('GET', '/me', token=token, device='UID-A')[0], 200)
        status, body = self.call('POST', '/auth/logout', {}, token, 'UID-A')
        self.assertEqual(status, 200)
        self.assertEqual(self.call('GET', '/me', token=token, device='UID-A')[1]['error']['code'], 'TOKEN_REVOKED')
        token = self.env['dist.api']._se24_issue(self.dev_a)
        self.d1.with_user(self.adm_um).action_deactivate()
        status, body = self.call('GET', '/me', token=token, device='UID-A')
        self.assertEqual((status, body['error']['code']), (401, 'ACCOUNT_DEACTIVATED'))
        token_c = self.api_token(self.d2, self.dev_c)
        self.dev_c.with_user(self.adm)._dist_block('stolen')
        self.assertEqual(self.call('GET', '/me', token=token_c, device='UID-C')[1]['error']['code'], 'DEVICE_BLOCKED')

    def test_first_login_gate_and_change_password(self):
        """INT-API-G10 / INT-API-03 / SE-25 / SM-08-T02 / NFR-SEC-05 (DEC-113 P-03): a new account may only change its password, log out and
        read /me; a wrong current password → 422 and the session stays; then the account is active, other tokens are
        revoked and a new token works."""
        status, body = self.login()
        token = body['data']['token']
        status, body = self.call('GET', '/business_days', token=token, device='UID-A')
        self.assertEqual((status, body['error']['code']), (403, 'PASSWORD_CHANGE_REQUIRED'))
        self.assertEqual(self.call('GET', '/me', token=token, device='UID-A')[1]['data']['must_change_password'], True)
        status, body = self.call('POST', '/auth/change_password', {'old_password': 'Bad-old-1', 'new_password': 'Better1x'},
                                 token, 'UID-A')
        self.assertEqual((status, body['error']['code']), (422, 'WRONG_CURRENT_PASSWORD'))
        self.assertEqual(self.call('GET', '/me', token=token, device='UID-A')[0], 200)   # the session stays
        status, body = self.call('POST', '/auth/change_password', {'old_password': 'Initial1', 'new_password': 'short'},
                                 token, 'UID-A')
        self.assertEqual((status, body['error']['code']), (422, 'WEAK_PASSWORD'))
        status, body = self.call('POST', '/auth/change_password', {'old_password': 'Initial1', 'new_password': 'Better1x'},
                                 token, 'UID-A')
        self.assertEqual(status, 200, body)
        new_token = body['data']['token']
        self.assertEqual(self.call('GET', '/me', token=token, device='UID-A')[1]['error']['code'], 'TOKEN_INVALID')
        self.assertEqual(self.call('GET', '/business_days', token=new_token, device='UID-A')[0], 200)
        self.d1.invalidate_recordset()
        self.assertEqual((self.d1.account_state, self.d1.password_changed), ('active', True))
        self.assertTrue(self.d1.first_login_on)

    def test_change_password_throttled(self):
        """SE-21 (DEC-113 P-02): wrong current passwords count against the same login limit, after the session."""
        token = self.api_token(self.d1, self.dev_a)
        for _i in range(5):
            self.call('POST', '/auth/change_password', {'old_password': 'Bad-old-1', 'new_password': 'Better1x'},
                      token, 'UID-A')
        status, body = self.call('POST', '/auth/change_password', {'old_password': 'Initial1', 'new_password': 'Better1x'},
                                 token, 'UID-A')
        self.assertEqual((status, body['error']['code']), (429, 'TOO_MANY_ATTEMPTS'))
        self.assertEqual(self.login()[1]['error']['code'], 'TOO_MANY_ATTEMPTS')   # the same limit for the login

    def test_me_and_heartbeat(self):
        """INT-API-05 / FR-SET-07 / INT-API-18 / SE-27."""
        token = self.api_token(self.d1, self.dev_a)
        status, body = self.call('GET', '/me', token=token, device='UID-A')
        data = body['data']
        self.assertEqual((data['distributor']['id'], data['region']['id'], data['vehicle']['id']),
                         (self.d1.id, self.r1.id, self.v1.id))
        self.assertEqual(data['vehicle']['warehouse']['name'], self.wh1.name)
        self.assertEqual(data['settings']['currency']['code'], self.syp.name)
        self.dev_a.invalidate_recordset()
        self.assertFalse(self.dev_a.last_sync_on)                    # INT-API-G9: /me does not count as a sync
        status, body = self.call('POST', '/heartbeat', {'unsynced_count': 7, 'app_version': '1.0.3'}, token, 'UID-A')
        self.assertEqual(status, 200)
        self.dev_a.invalidate_recordset()
        self.assertEqual((self.dev_a.unsynced_count, self.dev_a.app_version), (7, '1.0.3'))
        self.assertTrue(self.dev_a.unsynced_reported_on and self.dev_a.last_sync_on)

    def test_release_phone(self):
        """FR-DEV-05 (DEC-113 P-04): blocked devices only; a positive reported count needs the logged override; the
        record stays; the phone registers again as a new device of whoever signs in."""
        with self.assertRaises(UserError):
            self.dev_a.with_user(self.adm)._dist_release()                      # not blocked
        self.dev_a.with_user(self.adm)._dist_block('handed over')
        with self.assertRaises(AccessError):
            self.dev_a.with_user(self.sup)._dist_release(override=True)
        with self.assertRaisesRegex(UserError, 'override'):
            self.dev_a.with_user(self.adm)._dist_release()                      # 3 unsent reported
        self.dev_a.with_user(self.adm)._dist_release(override=True)
        self.assertEqual((self.dev_a.released_device_uid, self.dev_a.device_uid),
                         ('UID-A', 'released:%s' % self.dev_a.id))
        self.assertIn('override', self.dev_a.message_ids[0].body)
        with self.assertRaises(UserError):
            self.dev_a.with_user(self.adm).action_unblock()
        status, body = self.login(login='dist_d3', device='UID-A')
        self.assertEqual((status, body['data']['device_state']), (200, 'approved'))


@tagged('post_install', '-at_install')
class TestApiRead(_ApiBase):
    """G-READ: INT-API-06/08/09/11/17 and INT-API-G8 membership-and-version (DEC-113 P-06), with role scope."""

    def setUp(self):
        super().setUp()
        self.token = self.api_token(self.d1, self.dev_a)

    def get(self, path, **params):
        return self.call('GET', path, token=self.token, device='UID-A', params=params)

    def test_business_days_reasons_van_stock(self):
        """INT-API-06 (default = latest opened), INT-API-17 (active only), INT-API-11 (RPT-02)."""
        status, body = self.get('/business_days')
        items = body['data']['items']
        self.assertEqual((items[0]['id'], items[0]['default'], items[0]['distributor_day']), (self.bd.id, True, None))
        self.env['dist.cancel.reason'].create({'name': 'Old', 'code': 'OLD2', 'active': False})
        names = [r['name'] for r in self.get('/reasons')[1]['data']['items']]
        self.assertIn('Retailer refused', names)
        self.assertNotIn('Old', names)
        stock = {r['product_id']: r for r in self.get('/van_stock')[1]['data']['items']}
        self.assertEqual((stock[self.prod_a.id]['on_hand'], stock[self.prod_a.id]['available']), (50.0, 50.0))

    def test_catalog_membership_and_details(self):
        """INT-API-08 / INT-API-G8 / NFR-PER-03: only flagged products; keyset pages; details by ids; v changes with the price."""
        status, body = self.get('/catalog', mode='membership', limit=1)
        first = body['data']
        self.assertEqual(len(first['items']), 1)
        ids, after = [first['items'][0]['id']], first['next_after']
        while True:
            page = self.get('/catalog', mode='membership', limit=1, after=after)[1]['data']
            ids += [r['id'] for r in page['items']]
            if not page['has_more']:
                break
            after = page['next_after']
        self.assertIn(self.prod_a.id, ids)
        self.assertNotIn(self.prod_c.id, ids)
        rows = self.get('/catalog', ids='%s,%s' % (self.prod_a.id, self.prod_c.id))[1]['data']['items']
        self.assertEqual([r['id'] for r in rows], [self.prod_a.id])
        before = {r['id']: r['v'] for r in self.get('/catalog', mode='membership')[1]['data']['items']}
        self.env['product.pricelist.item'].create({'pricelist_id': self.pl1.id, 'applied_on': '0_product_variant',
                                                   'product_id': self.prod_a.id, 'fixed_price': 999.0})
        after_v = {r['id']: r['v'] for r in self.get('/catalog', mode='membership')[1]['data']['items']}
        self.assertNotEqual(before[self.prod_a.id], after_v[self.prod_a.id])

    def test_retailers_membership_scope(self):
        """INT-API-09 / RR-03 / G8: visible retailers only; a retailer moved to another region is absent from the next
        complete cycle and its details are omitted; open_balance is not returned (DEC-114)."""
        ids = [r['id'] for r in self.get('/retailers', mode='membership')[1]['data']['items']]
        self.assertIn(self.rt1.id, ids)
        self.assertNotIn(self.rt_r2.id, ids)
        self.assertIn(self.rt_ta.id, ids)                                       # own proposal To approve
        row = self.get('/retailers', ids=str(self.rt1.id))[1]['data']['items'][0]
        self.assertNotIn('open_balance', row)
        self.rt1.with_user(self.sup).write({'region_id': self.r2.id})
        ids = [r['id'] for r in self.get('/retailers', mode='membership')[1]['data']['items']]
        self.assertNotIn(self.rt1.id, ids)
        self.assertEqual(self.get('/retailers', ids=str(self.rt1.id))[1]['data']['items'], [])

    def test_arabic_names(self):
        """INT-API-G5 AC: with Accept-Language ar the product names are returned in Arabic."""
        self.env['res.lang']._activate_lang('ar_001')
        self.prod_a.with_context(lang='ar_001').name = 'ماء ١ لتر'
        status, body = self.call('GET', '/catalog', token=self.token, device='UID-A', lang='ar',
                                 params={'ids': str(self.prod_a.id)})
        self.assertEqual(body['data']['items'][0]['name'], 'ماء ١ لتر')

    def test_start_day_kept(self):
        """INT-API-07 (kept, DEC-113 P-13): creates the distributor-day once; idempotent."""
        first = self.call('POST', '/business_days/%s/start' % self.bd.id, {}, self.token, 'UID-A')[1]['data']
        again = self.call('POST', '/business_days/%s/start' % self.bd.id, {}, self.token, 'UID-A')[1]['data']
        self.assertEqual((first['id'], first['state']), (again['id'], 'open'))
        status, body = self.call('POST', '/business_days/0/start', {}, self.token, 'UID-A')
        self.assertEqual((status, body['error']['code']), (422, 'DAY_NOT_OPEN'))

    def test_validation_of_list_parameters(self):
        """INT-API-G8: a non-numeric cursor → 422."""
        status, body = self.get('/catalog', mode='membership', after='x')
        self.assertEqual((status, body['error']['code']), (422, 'VALIDATION_ERROR'))


@tagged('post_install', '-at_install')
class TestApiSync(_ApiBase):
    """G-SYNC-OWN, G-CANCEL, G-DEBT, G-DOCS: INT-API-10/12/13/14/15/16/19, SE-26 … SE-32 (DEC-112, DEC-113)."""

    def setUp(self):
        super().setUp()
        self.token = self.api_token(self.d1, self.dev_a)

    def s(self, *items):
        status, body = self.sync(self.token, 'UID-A', list(items))
        self.assertEqual(status, 200, body)
        return body['data']['results']

    def test_sale_accepted_duplicate_and_log_payload(self):
        """INT-API-12 / INT-API-16 / BR-11 / SE-26 / SE-28 / M-18 / NFR-AUD-03 / NFR-SEC-03 (DEC-113 P-01, P-05, P-13): the first sale creates the day after the
        opening snapshot; a resend is a duplicate with the same server id; each item writes one log row whose payload
        keeps only documented fields."""
        item = self.sale(2)
        item['password'] = 'secret-should-not-be-stored'
        item['lines'][0]['token'] = 'not-stored-either'
        first = self.s(item)[0]
        self.assertEqual(first['status'], 'accepted', first)
        day = self.env['dist.distributor.day'].search([('distributor_id', '=', self.d1.id), ('business_day_id', '=', self.bd.id)])
        self.assertEqual({(l.product_id, l.opening_qty) for l in day.line_ids}, {(self.prod_a, 50.0)})   # before the sale
        again = self.s(item)[0]
        self.assertEqual((again['status'], again['server_id'], again['client_uuid']),
                         ('duplicate', first['server_id'], item['client_uuid']))
        self.dev_a.invalidate_recordset()
        self.assertTrue(self.dev_a.last_sync_on)                     # INT-API-G9: /sync updates the last sync
        logs = self.env['dist.sync.log'].search([('client_uuid', '=', item['client_uuid'])], order='id')
        self.assertEqual(logs.mapped('result'), ['accepted', 'duplicate'])
        payload = json.loads(logs[0].payload)
        self.assertNotIn('password', payload)
        self.assertNotIn('token', payload['lines'][0])
        self.assertNotIn('secret-should-not-be-stored', logs[0].payload)
        self.assertEqual(logs[0].company_id, self.c1)

    def test_rejections_and_order(self):
        """INT-API-12/16 (DEC-113 P-05): results in request order tied to each client UUID; INSUFFICIENT_VAN_STOCK and
        DAY_NOT_OPEN are item rejections; a rejection is logged too."""
        too_much, ok, closed = self.sale(80), self.sale(1), self.sale(1, bd=self.bd)
        closed['business_day_id'] = 0
        results = self.s(too_much, ok, closed)
        self.assertEqual([r['client_uuid'] for r in results], [too_much['client_uuid'], ok['client_uuid'],
                                                               closed['client_uuid']])
        self.assertEqual([(r['status'], r['error_code']) for r in results],
                         [('rejected', 'INSUFFICIENT_VAN_STOCK'), ('accepted', None), ('rejected', 'DAY_NOT_OPEN')])
        self.assertTrue(results[0]['error_message'])
        log = self.env['dist.sync.log'].search([('client_uuid', '=', too_much['client_uuid'])])
        self.assertEqual((log.result, log.error_code), ('rejected', 'INSUFFICIENT_VAN_STOCK'))

    def test_no_vehicle(self):
        """SM-02-T01 G2 / D-06: a distributor without vehicle gets NO_VEHICLE on his first sale."""
        self.v3.sudo()._dist_system().write({'distributor_id': False})
        device = self.env['dist.device'].sudo().create({'distributor_id': self.d3.id, 'device_uid': 'UID-D3'})
        device._dist_system().write({'state': 'approved'})
        token = self.api_token(self.d3, device)
        status, body = self.sync(token, 'UID-D3', [self.sale(1)])
        self.assertEqual(body['data']['results'][0]['error_code'], 'NO_VEHICLE')

    def test_retailer_proposal_and_sale_to_it(self):
        """INT-API-15 / SM-07-T02 / BR-45 / FR-RET-04 / INT-ODOO-11 (DEC-113 P-12): disabled in office-only mode; otherwise a To-approve
        retailer in the caller's region with a supervisor activity; a sale in the same batch may use it."""
        self.c1.dist_retailer_creation_mode = 'office_only'
        rt = {'type': 'retailer', 'client_uuid': str(uuid.uuid4()), 'name': 'Hadi', 'shop_name': 'Hadi Shop',
              'phone': '963 11 222 333', 'address': 'Corner'}
        self.assertEqual(self.s(rt)[0]['error_code'], 'RETAILER_CREATION_DISABLED')
        self.c1.dist_retailer_creation_mode = 'office_and_app'
        sale = self.sale(1)
        sale.pop('retailer_id')
        sale['retailer_client_uuid'] = rt['client_uuid']
        results = self.s(sale, rt)                                  # processed retailer first (type order)
        self.assertEqual([r['status'] for r in results], ['accepted', 'accepted'], results)
        self.assertEqual(results[1]['warning'], 'DUPLICATE_PHONE')  # same digits as Ali, visible to d1 (FR-RET-03)
        retailer = self.env['dist.retailer'].browse(results[1]['server_id'])
        self.assertEqual((retailer.approval_state, retailer.region_id, retailer.created_by_distributor_id),
                         ('to_approve', self.r1, self.d1))
        self.assertTrue(retailer.activity_ids.filtered(lambda a: a.user_id == self.sup))

    def test_direct_creation_refused(self):
        """DEC-113 P-12 / ISSUE-12: outside the sync service a distributor creates no retailer, pre-invoice or
        collection, even by RPC with the ACL."""
        dst = self.d1.user_id
        with self.assertRaises(UserError):
            self.env['dist.retailer'].with_user(dst).create({'name': 'X', 'shop_name': 'X', 'phone': '1',
                                                             'region_id': self.r1.id})
        with self.assertRaises(UserError):
            self.env['dist.pre.invoice'].with_user(dst).create({'name': 'x'})

    def test_uuid_of_another_record_discloses_nothing(self):
        """INT-API-G7 / DEC-113 P-07: a client UUID already used by another distributor's record is NOT_FOUND, never a
        duplicate."""
        device = self.env['dist.device'].sudo().create({'distributor_id': self.d3.id, 'device_uid': 'UID-D3'})
        device._dist_system().write({'state': 'approved'})
        token3 = self.api_token(self.d3, device)
        item = self.sale(1)
        self.assertEqual(self.s(item)[0]['status'], 'accepted')
        with mute_logger('odoo.sql_db'):                     # the expected unique violation of the backstop
            status, body = self.sync(token3, 'UID-D3', [item])
        result = body['data']['results'][0]
        self.assertEqual((result['status'], result['error_code'], result['server_id'], result['name']),
                         ('rejected', 'NOT_FOUND', None, None))

    def test_cancel_idempotency(self):
        """INT-API-13 / SE-29 / D-08 (DEC-113 P-07): cancel accepted; the same action again → duplicate with the same
        record; another action on the cancelled sale → ALREADY_CANCELLED; an action UUID of another record →
        NOT_FOUND; a supervisor's cancel then the app's → ALREADY_CANCELLED."""
        s1, s2 = self.sale(1), self.sale(1)
        self.s(s1, s2)
        cancel = {'type': 'pre_invoice_cancel', 'client_uuid': str(uuid.uuid4()), 'pre_invoice_client_uuid': s1['client_uuid'],
                  'reason_id': self.cancel_reason.id}
        first = self.s(cancel)[0]
        self.assertEqual((first['status'], first['state']), ('accepted', 'cancelled'))
        again = self.s(cancel)[0]
        self.assertEqual((again['status'], again['server_id']), ('duplicate', first['server_id']))
        other = dict(cancel, client_uuid=str(uuid.uuid4()))
        self.assertEqual(self.s(other)[0]['error_code'], 'ALREADY_CANCELLED')
        reused = dict(cancel, pre_invoice_client_uuid=s2['client_uuid'])          # the UUID of the first action
        self.assertEqual(self.s(reused)[0]['error_code'], 'NOT_FOUND')
        invoice2 = self.env['dist.pre.invoice'].search([('client_uuid', '=', s2['client_uuid'])])
        self.env['dist.pre.invoice.cancel.wizard'].with_user(self.sup).create(
            {'pre_invoice_id': invoice2.id, 'reason_id': self.cancel_reason.id}).action_confirm()
        app = dict(cancel, client_uuid=str(uuid.uuid4()), pre_invoice_client_uuid=s2['client_uuid'])
        self.assertEqual(self.s(app)[0]['error_code'], 'ALREADY_CANCELLED')
        invoice1 = self.env['dist.pre.invoice'].search([('client_uuid', '=', s1['client_uuid'])])
        self.assertEqual((invoice1.state, invoice1.cancel_client_uuid, invoice1.cancelled_by_type),
                         ('cancelled', cancel['client_uuid'], 'distributor'))

    def test_cancel_guards(self):
        """INT-API-13 / INT-API-14 / BR-39: COLLECTION_EXCEEDS_DUE; HAS_COLLECTIONS, then DAY_LOCKED after Start closing;
        INVALID_REASON."""
        s1 = self.sale(2)
        self.s(s1)
        invoice = self.env['dist.pre.invoice'].search([('client_uuid', '=', s1['client_uuid'])])
        col = {'type': 'collection', 'client_uuid': str(uuid.uuid4()), 'business_day_id': self.bd.id,
               'pre_invoice_client_uuid': s1['client_uuid'], 'amount': 1.0, 'date_collected': '2026-11-25T09:00:00Z'}
        too_much = dict(col, client_uuid=str(uuid.uuid4()), amount=10_000_000.0)
        self.assertEqual(self.s(too_much)[0]['error_code'], 'COLLECTION_EXCEEDS_DUE')   # BR-39
        self.assertEqual(self.s(col)[0]['status'], 'accepted')
        cancel = {'type': 'pre_invoice_cancel', 'client_uuid': str(uuid.uuid4()), 'pre_invoice_client_uuid': s1['client_uuid'],
                  'reason_id': self.cancel_reason.id}
        self.assertEqual(self.s(cancel)[0]['error_code'], 'HAS_COLLECTIONS')
        self.assertEqual(self.s(dict(cancel, client_uuid=str(uuid.uuid4()), reason_id=0))[0]['error_code'], 'INVALID_REASON')
        invoice.distributor_day_id.with_user(self.whk).action_start_closing()
        self.assertEqual(self.s(dict(cancel, client_uuid=str(uuid.uuid4())))[0]['error_code'], 'DAY_LOCKED')

    def test_other_seller_debt_and_documents(self):
        """INT-API-10 / INT-API-14 / INT-API-19 / INT-API-G7 (DEC-112, DEC-113 P-06/P-09): d3 sees d1's open debt only by reference with the four
        fields, collects it by reference on his own day, and /my_documents never shows d1's invoice id."""
        sale = self.sale(3)
        self.s(sale)
        invoice = self.env['dist.pre.invoice'].search([('client_uuid', '=', sale['client_uuid'])])
        device = self.env['dist.device'].sudo().create({'distributor_id': self.d3.id, 'device_uid': 'UID-D3'})
        device._dist_system().write({'state': 'approved'})
        token3 = self.api_token(self.d3, device)
        page = self.call('GET', '/open_pre_invoices', token=token3, device='UID-D3', params={'mode': 'membership'})[1]['data']
        self.assertEqual([r['ref'] for r in page['items']], [invoice.dist_debt_ref])
        rows = self.call('GET', '/open_pre_invoices', token=token3, device='UID-D3',
                         params={'refs': invoice.dist_debt_ref})[1]['data']['items']
        self.assertEqual(set(rows[0]), {'ref', 'own', 'retailer_id', 'sale_date', 'currency', 'amount_due'})
        self.assertEqual((rows[0]['own'], rows[0]['retailer_id']), (False, self.rt1.id))
        own = self.call('GET', '/open_pre_invoices', token=self.token, device='UID-A',
                        params={'refs': invoice.dist_debt_ref})[1]['data']['items'][0]
        self.assertEqual((own['own'], own['id'], own['name']), (True, invoice.id, invoice.name))
        col = {'type': 'collection', 'client_uuid': str(uuid.uuid4()), 'business_day_id': self.bd.id,
               'debt_ref': invoice.dist_debt_ref, 'amount': 1.0, 'date_collected': '2026-11-25T10:00:00Z'}
        result = self.sync(token3, 'UID-D3', [col])[1]['data']['results'][0]
        self.assertEqual(result['status'], 'accepted', result)
        collection = self.env['dist.collection'].browse(result['server_id'])
        self.assertEqual((collection.distributor_id, collection.pre_invoice_id), (self.d3, invoice))
        docs = self.call('GET', '/my_documents', token=token3, device='UID-D3',
                         params={'business_day_id': self.bd.id})[1]['data']
        self.assertEqual(docs['collections'][0]['pre_invoice_ref'], invoice.dist_debt_ref)
        self.assertIsNone(docs['collections'][0]['pre_invoice_id'])
        self.assertEqual(set(docs['collections'][0]), {'id', 'name', 'client_uuid', 'business_day_id', 'amount',
                                                       'date_collected', 'state', 'lat', 'lng', 'gps_accuracy',
                                                       'pre_invoice_ref', 'retailer_id', 'pre_invoice_id',
                                                       'pre_invoice_client_uuid'})
        self.assertIsNone(docs['collections'][0]['pre_invoice_client_uuid'])
        mine = self.call('GET', '/my_documents', token=self.token, device='UID-A',
                         params={'business_day_id': self.bd.id})[1]['data']
        self.assertEqual(mine['pre_invoices'][0]['lines'][0]['qty_base'], 3.0)

    def test_amount_available_to_collect(self):
        """DEC-114 / INT-API-09 / INT-API-10 / INT-API-G8: the app's "Amount available to collect" is the sum of
        amount_due over the retailer's complete API-visible debt set. d3 reads every page of /open_pre_invoices
        (limit 1), gets his own debt and d1's debts listed under rt1, and their sum is rt1's back-office balance;
        /retailers carries no open_balance."""
        partial = self.sale(2)
        partial['amount_paid_at_sale'] = self.price_a / 2
        for item in (self.sale(1), partial):
            self.assertEqual(self.s(item)[0]['status'], 'accepted')
        device = self.env['dist.device'].sudo().create({'distributor_id': self.d3.id, 'device_uid': 'UID-D3'})
        device._dist_system().write({'state': 'approved'})
        token3 = self.api_token(self.d3, device)
        own = self.sync(token3, 'UID-D3', [self.sale(1)])[1]['data']['results'][0]
        self.assertEqual(own['status'], 'accepted', own)
        refs, after = [], None
        while True:                                                  # one complete membership cycle
            params = {'mode': 'membership', 'limit': '1'}
            if after:
                params['after'] = after
            page = self.call('GET', '/open_pre_invoices', token=token3, device='UID-D3', params=params)[1]['data']
            refs += [r['ref'] for r in page['items']]
            if not page['has_more']:
                break
            after = page['next_after']
        self.assertEqual(len(refs), 3)
        rows = self.call('GET', '/open_pre_invoices', token=token3, device='UID-D3',
                         params={'refs': ','.join(refs)})[1]['data']['items']
        self.assertEqual(sorted(r['own'] for r in rows), [False, False, True])
        available = sum(r['amount_due'] for r in rows if r['retailer_id'] == self.rt1.id)
        self.env.invalidate_all()
        balance = self.rt1.with_user(self.sup).open_balance
        self.assertAlmostEqual(available, balance, places=2)
        self.assertAlmostEqual(available, self.price_a * 3.5, places=2)
        retailer = self.call('GET', '/retailers', token=token3, device='UID-D3',
                             params={'ids': str(self.rt1.id)})[1]['data']['items'][0]
        self.assertNotIn('open_balance', retailer)

    def test_ts04_variant_1(self):
        """TS-04 (DEC-113 P-10, variant 1): 10 sales (one cancelled inside its sale, SM-03-T02), 2 collections and 1
        retailer = 13 items, all accepted; the resend is all duplicate and creates nothing."""
        self.c1.dist_retailer_creation_mode = 'office_and_app'
        sales = [self.sale(1) for _i in range(10)]
        sales[3]['cancelled'] = {'reason_id': self.cancel_reason.id, 'note': 'offline'}
        cols = [{'type': 'collection', 'client_uuid': str(uuid.uuid4()), 'business_day_id': self.bd.id,
                 'pre_invoice_client_uuid': sales[i]['client_uuid'], 'amount': 1.0,
                 'date_collected': '2026-11-25T11:00:00Z'} for i in (0, 1)]
        rt = {'type': 'retailer', 'client_uuid': str(uuid.uuid4()), 'name': 'TS04', 'shop_name': 'TS04', 'phone': '77'}
        batch = sales + cols + [rt]
        self.assertEqual(len(batch), 13)
        results = self.s(*batch)
        self.assertEqual({r['status'] for r in results}, {'accepted'}, results)
        cancelled = self.env['dist.pre.invoice'].search([('client_uuid', '=', sales[3]['client_uuid'])])
        self.assertEqual(cancelled.state, 'cancelled')
        counts = (self.env['dist.pre.invoice'].search_count([]), self.env['dist.collection'].search_count([]))
        self.assertEqual({r['status'] for r in self.s(*batch)}, {'duplicate'})
        self.assertEqual((self.env['dist.pre.invoice'].search_count([]), self.env['dist.collection'].search_count([])), counts)


@tagged('post_install', '-at_install')
class TestApiScenarios(_ApiBase):
    """Step 11 scenarios whose app rows reach the server (Part 14): TS-05, TS-06 rows 1-2, TS-08 (app creation and
    Deactivate), TS-09 (distributor token row)."""

    def setUp(self):
        super().setUp()
        self.token = self.api_token(self.d1, self.dev_a)

    def s(self, *items, token=None, device='UID-A'):
        status, body = self.sync(token or self.token, device, list(items))
        self.assertEqual(status, 200, body)
        return body['data']['results']

    def test_ts05_rejections(self):
        """TS-05: each rejection code; each appears unresolved in the sync log and on the monitoring card
        (FR-MON-01, FR-MON-04)."""
        self.c1.dist_retailer_creation_mode = 'office_only'
        closed = self.env['dist.business.day']._dist_system().create({
            'date': fields.Date.today() - timedelta(days=5), 'company_id': self.c1.id, 'state': 'closed',
            'opened_by_id': self.sup.id, 'opened_on': fields.Datetime.now() - timedelta(days=5)})   # FIXTURE-ONLY closed BD
        flagless = self.sale(1)
        flagless['lines'][0]['product_id'] = self.prod_c.id
        cases = [(self.sale(1, retailer=self.rt_r2), 'RETAILER_NOT_ALLOWED'), (flagless, 'PRODUCT_NOT_ALLOWED'),
                 (self.sale(500), 'INSUFFICIENT_VAN_STOCK'), (self.sale(1, bd=closed), 'DAY_NOT_OPEN'),
                 ({'type': 'retailer', 'client_uuid': str(uuid.uuid4()), 'name': 'R', 'shop_name': 'R', 'phone': '1'},
                  'RETAILER_CREATION_DISABLED')]
        for item, code in cases:
            self.assertEqual(self.s(item)[0]['error_code'], code, item)
        self.s(self.sale(1))
        day = self.env['dist.distributor.day'].search([('distributor_id', '=', self.d1.id), ('business_day_id', '=', self.bd.id)])
        day.with_user(self.whk).action_start_closing()
        self.assertEqual(self.s(self.sale(1))[0]['error_code'], 'DAY_LOCKED')
        logs = self.env['dist.sync.log'].search([('distributor_id', '=', self.d1.id), ('result', '=', 'rejected')])
        self.assertEqual(set(logs.mapped('error_code')), {c for _i, c in cases} | {'DAY_LOCKED'})
        self.assertFalse(any(logs.mapped('resolved')))
        card = day.with_user(self.sup)
        self.assertEqual(card.sync_rejected_count, len(logs.filtered(lambda l: l.business_day_id == self.bd)))
        self.assertTrue(card.mon_alert)

    def test_ts06_app_cancel_rows_1_2(self):
        """TS-06 rows 1-2 (BR-22): the distributor cancels in the app while Open → cancelled and the van quantity is
        available again; after Start closing → DAY_LOCKED. Rows 3-6 are the backend tests (TestAvailabilityAndClosing.test_cancel_*)."""
        first, second = self.sale(3), self.sale(1)
        self.s(first, second)
        available = lambda: self.v1.sudo()._dist_available_for_sale().get(self.prod_a, 0.0)
        before = available()
        cancel = {'type': 'pre_invoice_cancel', 'client_uuid': str(uuid.uuid4()), 'pre_invoice_client_uuid': first['client_uuid'],
                  'reason_id': self.cancel_reason.id}
        self.assertEqual(self.s(cancel)[0]['state'], 'cancelled')
        self.assertEqual(available() - before, 3.0)
        day = self.env['dist.distributor.day'].search([('distributor_id', '=', self.d1.id), ('business_day_id', '=', self.bd.id)])
        day.with_user(self.whk).action_start_closing()
        late = dict(cancel, client_uuid=str(uuid.uuid4()), pre_invoice_client_uuid=second['client_uuid'])
        self.assertEqual(self.s(late)[0]['error_code'], 'DAY_LOCKED')

    def test_ts08_app_retailer_deactivate_and_merge(self):
        """TS-08 (app creation, FR-RET-04 / FR-RET-08): rcX with rc1's phone → DUPLICATE_PHONE, To approve, a sale at
        once; rcY rejected with Deactivate is hidden for new sales (active false) and its open debt stays
        collectable; rcX merged into rc1 (FR-RET-07, DEC-115) leaves the app's retailer list and its debt is listed under
        rc1 with a new version."""
        self.c1.dist_retailer_creation_mode = 'office_and_app'
        rcx = {'type': 'retailer', 'client_uuid': str(uuid.uuid4()), 'name': 'rcX', 'shop_name': 'rcX', 'phone': self.rt1.phone}
        sale_x = self.sale(1)
        sale_x.pop('retailer_id')
        sale_x['retailer_client_uuid'] = rcx['client_uuid']
        res = self.s(rcx, sale_x)
        self.assertEqual((res[0]['warning'], res[1]['status']), ('DUPLICATE_PHONE', 'accepted'))
        rcy = {'type': 'retailer', 'client_uuid': str(uuid.uuid4()), 'name': 'rcY', 'shop_name': 'rcY', 'phone': '0950 123 456'}
        sale_y = self.sale(2)
        sale_y.pop('retailer_id')
        sale_y['retailer_client_uuid'] = rcy['client_uuid']
        res = self.s(rcy, sale_y)
        retailer = self.env['dist.retailer'].browse(res[0]['server_id'])
        action = retailer.with_user(self.sup).action_reject()
        self.env['dist.retailer.reject.wizard'].with_user(self.sup).with_context(**action['context']).create(
            {'mode': 'deactivate', 'note': 'duplicate'}).action_confirm()
        row = self.call('GET', '/retailers', token=self.token, device='UID-A', params={'ids': str(retailer.id)})[1]['data']['items']
        self.assertEqual(row[0]['active'], False)                                   # hidden for new sales
        col = {'type': 'collection', 'client_uuid': str(uuid.uuid4()), 'business_day_id': self.bd.id,
               'pre_invoice_client_uuid': sale_y['client_uuid'], 'amount': 1.0, 'date_collected': '2026-11-25T12:00:00Z'}
        self.assertEqual(self.s(col)[0]['status'], 'accepted')                    # still collectable (FR-RET-08)
        # Merge (FR-RET-07, DEC-115): rcX into rc1; the app's next cycle has no rcX, its debt is listed under rc1
        def get(path, **params):
            return self.call('GET', path, token=self.token, device='UID-A', params=params)
        rc_x = self.env['dist.retailer'].search([('client_uuid', '=', rcx['client_uuid'])])
        invoice_x = self.env['dist.pre.invoice'].search([('client_uuid', '=', sale_x['client_uuid'])])
        before = {r['ref']: r['v'] for r in get('/open_pre_invoices', mode='membership')[1]['data']['items']}
        balance = self.rt1.open_balance
        action = rc_x.with_user(self.sup).action_reject()
        self.env['dist.retailer.reject.wizard'].with_user(self.sup).with_context(**action['context']).create(
            {'mode': 'merge', 'target_id': self.rt1.id}).action_confirm()
        self.env.invalidate_all()
        self.assertEqual((invoice_x.retailer_id, rc_x.merged_into_id, rc_x.active), (self.rt1, self.rt1, False))
        self.assertAlmostEqual(self.rt1.open_balance, balance + invoice_x.amount_due, places=2)
        ids = [r['id'] for r in get('/retailers', mode='membership')[1]['data']['items']]
        self.assertNotIn(rc_x.id, ids)
        after = {r['ref']: r['v'] for r in get('/open_pre_invoices', mode='membership')[1]['data']['items']}
        self.assertNotEqual(before[invoice_x.dist_debt_ref], after[invoice_x.dist_debt_ref])     # the app refetches it
        row = get('/open_pre_invoices', refs=invoice_x.dist_debt_ref)[1]['data']['items'][0]
        self.assertEqual((row['retailer_id'], row['own']), (self.rt1.id, True))

    def test_ts09_token_scope(self):
        """TS-09 (INT-API-G7): a distributor's token cannot read another distributor's data: d2's debt of a retailer
        outside d1's region is neither listed nor collectable by d1."""
        self.env['stock.quant']._update_available_quantity(self.prod_a, self.v2.location_id, 5)
        token2 = self.api_token(self.d2, self.dev_c)
        sale = self.sale(1, retailer=self.rt_r2)
        self.assertEqual(self.s(sale, token=token2, device='UID-C')[0]['status'], 'accepted')
        ref = self.env['dist.pre.invoice'].search([('client_uuid', '=', sale['client_uuid'])]).dist_debt_ref
        refs = [r['ref'] for r in self.call('GET', '/open_pre_invoices', token=self.token, device='UID-A',
                                            params={'mode': 'membership'})[1]['data']['items']]
        self.assertNotIn(ref, refs)
        self.assertEqual(self.call('GET', '/open_pre_invoices', token=self.token, device='UID-A',
                                   params={'refs': ref})[1]['data']['items'], [])
        col = {'type': 'collection', 'client_uuid': str(uuid.uuid4()), 'business_day_id': self.bd.id, 'debt_ref': ref,
               'amount': 1.0, 'date_collected': '2026-11-25T12:00:00Z'}
        self.assertEqual(self.s(col)[0]['error_code'], 'NOT_FOUND')
        docs = self.call('GET', '/my_documents', token=self.token, device='UID-A',
                         params={'business_day_id': self.bd.id})[1]['data']
        self.assertFalse([p for p in docs['pre_invoices'] if p['client_uuid'] == sale['client_uuid']])


@tagged('post_install', '-at_install')
class TestApiServerBusy(_ApiBase):
    """D-09 through the real HTTP route (DEC-113 P-08): a lock held by another connection past the deadline → 503
    SERVER_BUSY; nothing of the request is committed (no item, no sync-log row); the resend of the same UUIDs is
    accepted once afterwards."""

    KEY = 7319900123

    def test_server_busy_commits_nothing(self):
        token = self.api_token(self.d1, self.dev_a)
        item = self.sale(1)
        attempts = []
        original = DistVehicle._dist_lock_van
        key = self.KEY

        def contended(vehicle):
            # the request waits on a lock another connection holds (real PostgreSQL lock_timeout, 55P03)
            attempts.append(time.monotonic())
            dist_common.dist_lock_wait(vehicle.env.cr)
            vehicle.env.cr.execute('SELECT pg_advisory_xact_lock(%s)', [key])
            return original(vehicle)

        holder = odoo.sql_db.db_connect(self.env.cr.dbname).cursor()
        try:
            holder.execute('SELECT pg_advisory_lock(%s)', [key])
            logs_before = self.env['dist.sync.log'].search_count([])
            with patch.object(DistVehicle, '_dist_lock_van', contended), mute_logger('odoo.sql_db', 'odoo.http'):
                started = time.monotonic()
                status, body = self.sync(token, 'UID-A', [item])
                elapsed = time.monotonic() - started
        finally:
            holder.execute('SELECT pg_advisory_unlock(%s)', [key])
            holder.close()
        self.assertEqual((status, body['error']['code'], body['error']['details']['retry_after']), (503, 'SERVER_BUSY', 30))
        self.assertGreater(len(attempts), 1)                       # Odoo retried the whole request
        self.assertLessEqual(elapsed, 46 + 5, 'response-time target (DEC-113 P-08) under test conditions')
        self.assertEqual(self.env['dist.sync.log'].search_count([]), logs_before)
        self.assertFalse(self.env['dist.pre.invoice'].search([('client_uuid', '=', item['client_uuid'])]))
        status, body = self.sync(token, 'UID-A', [item])            # the app resends the same UUID
        self.assertEqual(body['data']['results'][0]['status'], 'accepted')
        self.assertEqual(self.sync(token, 'UID-A', [item])[1]['data']['results'][0]['status'], 'duplicate')
