"""Step 7 mobile API services (Part 11, DEC-112, DEC-113). Business logic only; ``controllers/api.py`` parses the
request, runs the pipeline stages in order and serializes the answer (NFR-MNT-02).

Pipeline (DEC-113 P-01, `step07_decision_packet.md` §1): HTTPS → body → app version → (login: SE-21 throttle and
standard authentication | other calls: SE-33 token lookup) → identity switch → caller checks as the distributor
→ first-login gate → endpoint. Elevation exists only inside the named actions SE-21 … SE-33 and the documented
product / price / packaging / stock reads (SEC-R4); each is limited to the ids its own checks found."""
import hashlib
import json
import logging
import secrets
from datetime import datetime

from psycopg2 import IntegrityError, OperationalError

from odoo import _, api, fields, models
from odoo.exceptions import AccessDenied, AccessError, MissingError, UserError, ValidationError

from .dist_pre_invoice import DistSyncError
from .dist_sync_log import PAYLOAD_FIELDS

_logger = logging.getLogger(__name__)

DST = 'dist_van_sales.group_dist_distributor'
ADM = 'dist_van_sales.group_dist_admin'
SUP = 'dist_van_sales.group_dist_supervisor'
TYPE_ORDER = {'retailer': 0, 'pre_invoice': 1, 'pre_invoice_cancel': 2, 'collection': 3}
MAX_ITEMS = 200
GATE_ALLOWED = ('change_password', 'logout', 'me')     # INT-API-G10


class DistApiError(Exception):
    """A call-level answer (HTTP status, Part 11 §11.3 code)."""

    def __init__(self, status, code, message, details=None):
        super().__init__(code)
        self.status, self.code, self.message, self.details = status, code, message, details or {}


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _version(values):
    """INT-API-G8 ``v``: a short hash of what the app displays for the row."""
    return hashlib.sha1(json.dumps(values, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _utc(dt):
    return dt.strftime('%Y-%m-%dT%H:%M:%SZ') if dt else None


def parse_utc(value):
    """ISO-8601 UTC (``…Z`` or ``+00:00``) → naive UTC datetime; ValueError otherwise."""
    if not isinstance(value, str):
        raise ValueError('datetime')
    text = value.strip().replace('Z', '+00:00')
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is not None:
        dt = (dt - dt.utcoffset()).replace(tzinfo=None)
    return dt


class DistApi(models.AbstractModel):
    _name = 'dist.api'
    _description = 'Distribution mobile API services'

    # ================================================================== before identity
    @api.model
    def _se33_token_lookup(self, token, device_uid):
        """SE-33 ``api.token_lookup`` (INT-API-G3, NFR-SEC-03: only the hash is compared): one read of the device by token hash; decides the D-05 code before the identity
        is known (DEC-113 P-04): TOKEN_INVALID → DEVICE_BLOCKED → ACCOUNT_DEACTIVATED → TOKEN_REVOKED. Nothing is
        written and nothing about the device is returned except the user id for the identity switch."""
        if not token or not device_uid:
            raise DistApiError(401, 'TOKEN_INVALID', _('The session is not valid. Sign in again.'))
        device = self.env['dist.device'].sudo().with_context(active_test=False).search(   # SE-33
            [('token_hash', '=', _hash(token))], limit=1)          # SE-33: this row only
        if not device or device.device_uid != device_uid or device.state == 'pending':
            raise DistApiError(401, 'TOKEN_INVALID', _('The session is not valid. Sign in again.'))
        if device.state == 'blocked':
            raise DistApiError(401, 'DEVICE_BLOCKED', _('This device is blocked. Contact the administrator.'))
        distributor = device.distributor_id
        if distributor.account_state == 'deactivated' or not distributor.user_id.active or not distributor.active:
            raise DistApiError(401, 'ACCOUNT_DEACTIVATED', _('Your account is deactivated.'))
        if device.token_revoked_on:
            raise DistApiError(401, 'TOKEN_REVOKED', _('The session has ended. Sign in again.'))
        return {'user_id': distributor.user_id.id, 'device_id': device.id, 'distributor_id': distributor.id}

    @api.model
    def _api_login_authenticate(self, login, password):
        """INT-API-01 before identity: SE-21 throttle, then the standard ``res.users`` authentication (its own
        cursor). Returns (uid, throttle key); a failure records one SE-21 row and answers 401 or 429."""
        Attempt = self.env['dist.login.attempt']
        key, retry = Attempt._se21_check(login)
        if retry:
            raise DistApiError(429, 'TOO_MANY_ATTEMPTS', _('Too many failed attempts. Try again later.'),
                               {'retry_after': retry})
        try:
            user_id = self.env.registry['res.users'].authenticate(self.env.cr.dbname, login, password, {'interactive': True})
        except AccessDenied as exc:
            if 'Too many login failures' in str(exc.args[0] if exc.args else ''):
                raise DistApiError(429, 'TOO_MANY_ATTEMPTS', _('Too many failed attempts. Try again later.'),
                                   {'retry_after': 60})
            Attempt._se21_record(key, False)
            raise DistApiError(401, 'INVALID_CREDENTIALS', _('Wrong login or password.'))
        return user_id, key

    # ================================================================== caller checks (stage 5b), as the user
    @api.model
    def _api_caller(self, info):
        """Stage 5b (INT-API-G7): the user holds DST; his own distributor (RR-02a) and device (RR-02d) are the ones SE-33 found."""
        user = self.env.user
        distributor = self.env['dist.distributor'].search([('user_id', '=', user.id)], limit=1)
        device = self.env['dist.device'].search([('id', '=', info['device_id'])], limit=1)
        if not user.has_group(DST) or distributor.id != info['distributor_id'] or not device \
                or device.distributor_id != distributor or device.state != 'approved':
            raise DistApiError(401, 'TOKEN_INVALID', _('The session is not valid. Sign in again.'))
        return {'distributor': distributor, 'device': device, 'user': user}

    @api.model
    def _api_gate(self, caller, endpoint):
        """Stage 6, INT-API-G10 / NFR-SEC-05 (DEC-113 P-03)."""
        if caller['distributor'].account_state == 'new' and endpoint not in GATE_ALLOWED:
            raise DistApiError(403, 'PASSWORD_CHANGE_REQUIRED', _('Change your password before working.'))

    # ================================================================== G-AUTH
    @api.model
    def _api_login_device(self, key, params):
        """INT-API-01 after the identity switch: SE-22 lookup, SE-23 bind, SE-24 issue (DEC-113 P-04)."""
        Attempt = self.env['dist.login.attempt']
        user = self.env.user
        distributor = self.env['dist.distributor'].search([('user_id', '=', user.id)], limit=1)
        if not user.has_group(DST) or not distributor:
            Attempt._se21_record(key, False)
            raise DistApiError(401, 'INVALID_CREDENTIALS', _('Wrong login or password.'))
        if distributor.account_state == 'deactivated' or not distributor.active:
            raise DistApiError(401, 'ACCOUNT_DEACTIVATED', _('Your account is deactivated.'))
        Attempt._se21_record(key, True)
        distributor._dist_lock()
        Device = self.env['dist.device'].sudo().with_context(active_test=False)   # SE-22
        device = Device.search([('device_uid', '=', params['device_uid'])], limit=1)      # SE-22
        info = {'model': params.get('device_model'), 'os_version': params.get('os_version'),
                'app_version': params.get('app_version')}
        if device and device.distributor_id != distributor:
            raise DistApiError(403, 'DEVICE_IN_USE', _('This phone is registered to another distributor. '
                                                       'Contact the administrator.'))
        if device and device.state == 'blocked':
            raise DistApiError(401, 'DEVICE_BLOCKED', _('This device is blocked. Contact the administrator.'))
        if not device:
            device = self._se23_bind(distributor, params['device_uid'], info)
        if device.state == 'pending':
            return {'status': 403, 'code': 'DEVICE_PENDING_APPROVAL',
                    'message': _('Waiting for administrator approval.'), 'details': {'device_state': 'pending'}}
        token = self._se24_issue(device, info)
        return {'data': {'token': token, 'device_state': device.state,
                         'must_change_password': distributor.account_state == 'new',
                         'distributor': {'id': distributor.id, 'code': distributor.code, 'name': distributor.name}}}

    @api.model
    def _se23_bind(self, distributor, device_uid, info):
        """SE-23 ``api.device_bind``: the caller's own device; ``approved`` when he has no device record at all
        (SM-09-T01), else ``pending`` with the SE-31 activity for ADM (SM-09-T02)."""
        Device = self.env['dist.device'].sudo().with_context(active_test=False)   # SE-23
        first = not Device.search_count([('distributor_id', '=', distributor.id)])
        values = dict(info, distributor_id=distributor.id, device_uid=device_uid,
                      state='approved' if first else 'pending', company_id=distributor.company_id.id)
        if first:
            values['bound_on'] = fields.Datetime.now()
        try:
            with self.env.cr.savepoint():
                device = Device._dist_system().create(values)       # SE-23: this row only
        except IntegrityError:
            # a concurrent first login bound the phone or the first device: the app retries the login
            raise DistApiError(503, 'SERVER_BUSY', _('The server is busy. Try again.'), {'retry_after': 5})
        if not first:
            self._se31_activity(device, ADM, _('Device approval'),
                                _('Distributor %(d)s signed in from a new device %(uid)s.', d=distributor.display_name,
                                  uid=device_uid))
        return device

    @api.model
    def _se24_issue(self, device, info=None):
        """SE-24 issue: a new token replaces the previous one (INT-API-01); NFR-SEC-02: 32 random bytes, only the SHA-256
        hash is stored."""
        token = secrets.token_urlsafe(32)
        values = {'token_hash': _hash(token), 'token_issued_on': fields.Datetime.now(), 'token_revoked_on': False}
        values.update({k: v for k, v in (info or {}).items() if v})
        device.sudo()._dist_system().write(values)                  # SE-24: the caller's own device
        return token

    @api.model
    def _se24_revoke(self, devices):
        """SE-24 revoke: keeps the hash, so SE-33 can answer TOKEN_REVOKED."""
        devices.filtered(lambda d: not d.token_revoked_on).sudo()._dist_system().write(   # SE-24
            {'token_revoked_on': fields.Datetime.now()})

    @api.model
    def _api_change_password(self, caller, params):
        """INT-API-03 (DEC-113 P-02/P-03): session already valid; wrong current password → 422 and one SE-21 row;
        BR-31 → WEAK_PASSWORD; then SE-25 effects, SE-24 revokes the other devices and issues a new token."""
        from ..wizards.distributor_account import _check_password_policy
        Attempt = self.env['dist.login.attempt']
        user, distributor, device = caller['user'], caller['distributor'], caller['device']
        key, retry = Attempt._se21_check(user.login)
        if retry:
            raise DistApiError(429, 'TOO_MANY_ATTEMPTS', _('Too many failed attempts. Try again later.'),
                               {'retry_after': retry})
        try:
            self.env['res.users']._check_credentials(params['old_password'], {'interactive': True})
        except AccessDenied:
            Attempt._se21_record(key, False)
            return {'status': 422, 'code': 'WRONG_CURRENT_PASSWORD', 'message': _('The current password is wrong.')}
        try:
            _check_password_policy(params['new_password'])
        except UserError as exc:
            raise DistApiError(422, 'WEAK_PASSWORD', exc.args[0])
        self.env['res.users'].change_password(params['old_password'], params['new_password'])
        Attempt._se21_record(key, True)
        values = {'password_changed': True}                       # SE-25 / SM-08-T02 new → active
        if not distributor.first_login_on:
            values['first_login_on'] = fields.Datetime.now()
        if distributor.account_state == 'new':
            values['account_state'] = 'active'
        distributor.sudo()._dist_system().write(values)   # SE-25
        others = self.env['dist.device'].search([('distributor_id', '=', distributor.id), ('id', '!=', device.id)])
        self._se24_revoke(others)
        return {'data': {'ok': True, 'token': self._se24_issue(device)}}

    @api.model
    def _api_logout(self, caller):
        """INT-API-04: revokes the current token."""
        self._se24_revoke(caller['device'])
        return {'data': {'ok': True}}

    @api.model
    def _api_me(self, caller):
        """INT-API-05 / FR-SET-07, as the distributor."""
        distributor = caller['distributor']
        company = distributor.company_id
        vehicle = distributor.vehicle_id
        currency = company.sudo().dist_pricelist_id.currency_id or company.currency_id   # SEC-R4 price data
        return {'data': {
            'distributor': {'id': distributor.id, 'code': distributor.code, 'name': distributor.name,
                            'phone': distributor.phone or None},
            'region': {'id': distributor.region_id.id, 'name': distributor.region_id.name},
            'vehicle': vehicle and {'id': vehicle.id, 'name': vehicle.name, 'plate': vehicle.plate_number,
                                    'warehouse': {'id': vehicle.home_warehouse_id.id,
                                                  'name': vehicle.home_warehouse_name}} or None,
            'settings': {'retailer_creation_mode': company.dist_retailer_creation_mode,
                         'currency': {'code': currency.name, 'symbol': currency.symbol,
                                      'decimals': currency.decimal_places},
                         'unsynced_warning_hours': company.dist_unsynced_warning_hours,
                         'api_page_size': self._api_page_size()},
            'must_change_password': distributor.account_state == 'new',
        }}

    @api.model
    def _api_heartbeat(self, caller, params):
        """INT-API-18 / SE-27 (INT-API-G9)."""
        self._se27_heartbeat(caller['device'], params.get('unsynced_count'), params.get('app_version'))
        return {'data': {'ok': True}}

    @api.model
    def _se27_heartbeat(self, device, unsynced_count=None, app_version=None):
        """SE-27 ``api.device_heartbeat``: the caller's own device only."""
        now = fields.Datetime.now()
        values = {'last_sync_on': now}
        if unsynced_count is not None:
            values.update(unsynced_count=unsynced_count, unsynced_reported_on=now)
        if app_version:
            values['app_version'] = app_version
        device.sudo()._dist_system().write(values)   # SE-27
        return True

    # ================================================================== helpers
    @api.model
    def _api_page_size(self):
        try:
            return max(1, int(self.env['ir.config_parameter'].sudo().get_param('dist_van_sales.api_page_size') or 500))   # INT-API-G8
        except ValueError:
            return 500

    @api.model
    def _api_limit(self, params):
        size = self._api_page_size()
        try:
            limit = int(params.get('limit') or size)
        except (TypeError, ValueError):
            raise DistApiError(422, 'VALIDATION_ERROR', _('Invalid limit.'), {'field': 'limit'})
        return max(1, min(limit, size))

    @api.model
    def _api_id_list(self, value, field='ids'):
        try:
            ids = [int(v) for v in str(value).split(',') if v.strip()]
        except ValueError:
            raise DistApiError(422, 'VALIDATION_ERROR', _('Invalid list.'), {'field': field})
        if len(ids) > self._api_page_size():
            raise DistApiError(422, 'VALIDATION_ERROR', _('Too many ids.'), {'field': field})
        return ids

    @api.model
    def _api_membership(self, rows, key, limit):
        rows = sorted(rows, key=lambda r: r[key])
        page = rows[:limit]
        return {'items': page, 'has_more': len(rows) > limit, 'next_after': page[-1][key] if page else None}

    @api.model
    def _api_after(self, params, numeric=True):
        value = params.get('after')
        if value in (None, ''):
            return 0 if numeric else ''
        if numeric:
            try:
                return int(value)
            except (TypeError, ValueError):
                raise DistApiError(422, 'VALIDATION_ERROR', _('Invalid cursor.'), {'field': 'after'})
        return str(value)

    @api.model
    def _se31_activity(self, record, group_xmlid, summary, note, users=None):   # INT-ODOO-11: activity_schedule, Distribution type
        """SE-31 ``api.schedule_activity``: one fixed Distribution activity per recipient on the record this caller
        created in this request."""
        atype = self.env.ref('dist_van_sales.mail_act_distribution')
        if users is None:
            group = self.env.ref(group_xmlid).sudo()   # SE-31
            users = group.users.filtered(lambda u: u.active and not u.share and record.company_id in u.company_ids)
        for user in users:
            record.sudo().activity_schedule(activity_type_id=atype.id, user_id=user.id, summary=summary, note=note,   # SE-31
                                            date_deadline=fields.Date.context_today(self))

    # ================================================================== G-READ
    @api.model
    def _api_business_days(self, caller):
        """INT-API-06: Open BDs of the distributor's company, latest opened first, ``default`` on the first."""
        distributor = caller['distributor']
        days = self.env['dist.business.day'].search([('state', '=', 'open'),
                                                     ('company_id', '=', distributor.company_id.id)],
                                                    order='opened_on desc, id desc')
        own = {d.business_day_id.id: d for d in self.env['dist.distributor.day'].search(
            [('distributor_id', '=', distributor.id), ('business_day_id', 'in', days.ids)])}
        items = []
        for index, bd in enumerate(days):
            dday = own.get(bd.id)
            items.append({'id': bd.id, 'name': bd.name, 'date': fields.Date.to_string(bd.date),
                          'opened_on': _utc(bd.opened_on), 'default': index == 0,
                          'distributor_day': dday and {'id': dday.id, 'state': dday.state} or None})
        return {'data': {'items': items}}

    @api.model
    def _api_reasons(self, caller):
        """INT-API-17: active cancel reasons of the company or shared."""
        company = caller['distributor'].company_id
        reasons = self.env['dist.cancel.reason'].search([('company_id', 'in', (company.id, False))], order='name, id')
        return {'data': {'items': [{'id': r.id, 'name': r.name} for r in reasons]}}

    @api.model
    def _api_van_stock(self, caller):
        """INT-API-11 / RPT-02 for the distributor's vehicle (SEC-R4 stock read)."""
        vehicle = caller['distributor'].vehicle_id
        if not vehicle:
            return {'data': {'items': []}}
        van = vehicle.sudo()                                      # SEC-R4: stock data of this vehicle only
        on_hand = van._dist_van_quantities()
        available = van._dist_available_for_sale()
        items = []
        for product in sorted(set(on_hand) | set(available), key=lambda p: p.id):
            hand = on_hand.get(product, 0.0)
            avail = available.get(product, 0.0)
            items.append({'product_id': product.id, 'on_hand': hand, 'sold_not_transferred': hand - avail,
                          'available': avail})
        return {'data': {'items': items}}

    @api.model
    def _api_catalog_products(self, company, extra=None, limit=None):
        """INT-API-08 catalog set; ``extra`` / ``limit`` give the keyset page in SQL (NFR-PER-03)."""
        return self.env['product.product'].sudo().with_context(active_test=True).search([   # SEC-R4 product data
            ('dist_sold_by_distributors', '=', True), ('sale_ok', '=', True), ('type', '=', 'product'),
            ('company_id', 'in', (company.id, False))] + (extra or []), order='id', limit=limit)

    @api.model
    def _api_catalog_rows(self, company, products):     # INT-ODOO-08: product barcode (base unit), packaging barcode and qty
        pricelist = company.sudo().dist_pricelist_id   # SEC-R4
        prices = pricelist._get_products_price(products, 1.0) if pricelist else {}
        currency = pricelist.currency_id or company.currency_id
        rows = []
        for product in products:
            row = {'id': product.id, 'name': product.with_context(lang=self.env.lang).display_name,
                   'default_code': product.default_code or None, 'barcode': product.barcode or None,
                   'uom': {'id': product.uom_id.id, 'name': product.uom_id.name},
                   'price': currency.round(prices.get(product.id, 0.0)),
                   'packagings': [{'id': p.id, 'name': p.name, 'qty': p.qty, 'barcode': p.barcode or None}
                                  for p in product.packaging_ids.sorted('id')]}
            rows.append(row)
        return rows

    @api.model
    def _api_catalog(self, caller, params):
        """INT-API-08 by membership-and-version (INT-API-G8, DEC-113 P-06)."""
        company = caller['distributor'].company_id
        pricelist = company.sudo().dist_pricelist_id   # SEC-R4
        version = max(pricelist.item_ids.mapped('write_date'), default=None) if pricelist else None
        if params.get('ids') is not None:
            ids = self._api_id_list(params['ids'])
            products = self._api_catalog_products(company, [('id', 'in', ids)])
            return {'data': {'items': self._api_catalog_rows(company, products), 'price_list_version': _utc(version)}}
        after, limit = self._api_after(params), self._api_limit(params)
        products = self._api_catalog_products(company, [('id', '>', after)], limit + 1)
        rows = [{'id': r['id'], 'v': _version(r)} for r in self._api_catalog_rows(company, products)]
        data = self._api_membership(rows, 'id', limit)
        data['price_list_version'] = _utc(version)
        return {'data': data}

    @api.model
    def _api_retailer_set(self, caller, after=0, limit=None):
        """Visible retailers (RR-03, as the caller) that may take a new transaction: active ones, and archived ones
        that still have an open debt (FR-RET-08: collect only); keyset on the id in SQL (NFR-PER-03)."""
        Retailer = self.env['dist.retailer'].with_context(active_test=False)
        active = Retailer.search([('active', '=', True), ('id', '>', after)], order='id', limit=limit)
        archived = Retailer.search([('active', '=', False), ('id', '>', after)], order='id')
        if archived:
            with_debt = {d['retailer_id'] for d in self._api_debt_rows(caller)}
            archived = archived.filtered(lambda r: r.id in with_debt)
        return (active | archived).sorted('id')[:limit] if limit else (active | archived).sorted('id')

    @api.model
    def _api_retailer_row(self, retailer):
        return {'id': retailer.id, 'ref': retailer.ref, 'client_uuid': retailer.client_uuid or None,
                'name': retailer.name, 'shop_name': retailer.shop_name, 'phone': retailer.phone,
                'region_id': retailer.region_id.id, 'address': retailer.address or None,
                'lat': retailer.latitude or None, 'lng': retailer.longitude or None,
                'approval_state': retailer.approval_state, 'active': retailer.active}

    @api.model
    def _api_retailers(self, caller, params):
        """INT-API-09 by membership-and-version. ``open_balance`` is not returned (DEC-114): the company-wide
        balance stays in the back office; the app sums the retailer's ``/open_pre_invoices`` rows instead."""
        if params.get('ids') is not None:
            ids = set(self._api_id_list(params['ids']))
            visible = self.env['dist.retailer'].with_context(active_test=False).search([('id', 'in', list(ids))])
            return {'data': {'items': [self._api_retailer_row(r) for r in visible.sorted('id')]}}
        after, limit = self._api_after(params), self._api_limit(params)
        retailers = self._api_retailer_set(caller, after, limit + 1)
        rows = [{'id': r.id, 'v': _version(self._api_retailer_row(r))} for r in retailers]
        return {'data': self._api_membership(rows, 'id', limit)}

    # ================================================================== G-DEBT
    @api.model
    def _api_sale_date(self, invoice):
        return fields.Date.to_string(fields.Datetime.context_timestamp(self, invoice.date_sale).date())

    @api.model
    def _api_own_debt_row(self, invoice):
        return {'ref': invoice.dist_debt_ref, 'own': True, 'id': invoice.id, 'name': invoice.name,
                'client_uuid': invoice.client_uuid, 'retailer_id': invoice.retailer_id.id,
                'business_day_date': fields.Date.to_string(invoice.business_day_id.date),
                'sale_date': self._api_sale_date(invoice), 'currency': invoice.currency_id.name,
                'amount_total': invoice.amount_total, 'amount_due': invoice.amount_due}

    @api.model
    def _api_debt_rows(self, caller, after_ref=None, refs=None, limit=None):
        """INT-API-10 rows: the caller's own open sales (RR-02b) of visible retailers, and other sellers' open debts
        through SE-32 (DEC-112: four fields, grouped under the visible retailer). Keyed by the opaque reference."""
        distributor = caller['distributor']
        company = distributor.company_id
        visible = self.env['dist.retailer'].with_context(active_test=False).search([])
        domain = [('distributor_id', '=', distributor.id), ('state', '!=', 'cancelled'), ('amount_due', '>', 0),
                  ('company_id', '=', company.id), ('retailer_id', 'in', visible.ids)]
        if after_ref:
            domain.append(('dist_debt_ref', '>', after_ref))
        if refs is not None:
            domain.append(('dist_debt_ref', 'in', refs))
        own = [self._api_own_debt_row(i) for i in self.env['dist.pre.invoice'].search(domain, order='dist_debt_ref',
                                                                                      limit=limit)]
        others = self.env['dist.pre.invoice']._dist_se32_debts(distributor, company, after_ref=after_ref, refs=refs,
                                                                limit=limit)
        for row in others:
            row.pop('_internal', None)
            row['own'] = False
        return own + others

    @api.model
    def _api_open_pre_invoices(self, caller, params):
        """INT-API-10 by membership on ``dist_debt_ref`` (DEC-113 P-06); details by ``refs``."""
        if params.get('refs') is not None:
            refs = [r for r in str(params['refs']).split(',') if r.strip()]
            if len(refs) > self._api_page_size():
                raise DistApiError(422, 'VALIDATION_ERROR', _('Too many references.'), {'field': 'refs'})
            rows = sorted(self._api_debt_rows(caller, refs=refs), key=lambda r: r['ref'])
            return {'data': {'items': rows}}
        after, limit = self._api_after(params, numeric=False), self._api_limit(params)
        rows = [{'ref': r['ref'], 'v': _version(r)}
                for r in self._api_debt_rows(caller, after_ref=after or None, limit=limit + 1)]
        return {'data': self._api_membership(rows, 'ref', limit)}

    # ================================================================== G-DOCS
    @api.model
    def _api_my_documents(self, caller, params):
        """INT-API-19: own pre-invoices and collections of one BD (DEC-113 P-09): a collection names its pre-invoice by
        reference; ``pre_invoice_id`` / ``pre_invoice_client_uuid`` only for the caller's own sale. ``retailer_id`` (DEC-117
        B-1) only when the caller can read that retailer now (RR-03, archived included), else null."""
        try:
            bd_id = int(params.get('business_day_id'))
        except (TypeError, ValueError):
            raise DistApiError(422, 'VALIDATION_ERROR', _('business_day_id is required.'), {'field': 'business_day_id'})
        distributor = caller['distributor']
        invoices = self.env['dist.pre.invoice'].search([('distributor_id', '=', distributor.id),
                                                        ('business_day_id', '=', bd_id)], order='id')
        collections = self.env['dist.collection'].search([('distributor_id', '=', distributor.id),
                                                          ('business_day_id', '=', bd_id)], order='id')
        own_targets = {i.id: i for i in self.env['dist.pre.invoice'].search(
            [('distributor_id', '=', distributor.id), ('id', 'in', collections.mapped('pre_invoice_id').ids)])}
        # the caller's own collections store their pre-invoice's retailer (related, follows a merge); the id is given
        # only for a retailer the caller's record rules let it read at request time
        readable = set(self.env['dist.retailer'].with_context(active_test=False).search(
            [('id', 'in', collections.mapped('retailer_id').ids)]).ids)
        pre = []
        for inv in invoices:
            pre.append({'id': inv.id, 'name': inv.name, 'client_uuid': inv.client_uuid, 'ref': inv.dist_debt_ref,
                        'business_day_id': inv.business_day_id.id, 'retailer_id': inv.retailer_id.id,
                        'date_sale': _utc(inv.date_sale), 'state': inv.state, 'payment_state': inv.payment_state,
                        'currency': inv.currency_id.name, 'amount_total': inv.amount_total,
                        'amount_paid_at_sale': inv.amount_paid_at_sale, 'amount_due': inv.amount_due,
                        'receipt_number': inv.receipt_number or None, 'lat': inv.latitude or None,
                        'lng': inv.longitude or None, 'gps_accuracy': inv.gps_accuracy or None,
                        'cancel_reason_id': inv.cancel_reason_id.id or None, 'cancel_note': inv.cancel_note or None,
                        'lines': [{'product_id': l.product_id.id, 'packaging_id': l.packaging_id.id or None,
                                   'qty_entered': l.qty_entered, 'qty_base': l.qty_base,
                                   'price_unit_base': l.price_unit_base, 'price_subtotal': l.price_subtotal}
                                  for l in inv.line_ids]})
        cols = []
        for col in collections:
            own = own_targets.get(col.pre_invoice_id.id)
            cols.append({'id': col.id, 'name': col.name, 'client_uuid': col.client_uuid,
                         'business_day_id': col.business_day_id.id, 'amount': col.amount,
                         'date_collected': _utc(col.date_collected), 'state': col.state, 'lat': col.latitude or None,
                         'lng': col.longitude or None, 'gps_accuracy': col.gps_accuracy or None,
                         'pre_invoice_ref': col.pre_invoice_ref,
                         'retailer_id': col.retailer_id.id if col.retailer_id.id in readable else None,
                         'pre_invoice_id': own.id if own else None,
                         'pre_invoice_client_uuid': own.client_uuid if own else None})
        return {'data': {'pre_invoices': pre, 'collections': cols}}

    # ================================================================== SE-28
    @api.model
    def _se28_ensure_day(self, distributor, bd_id):
        """SE-28 ``api.ensure_distributor_day``: checked first as the caller (BD readable and open, distributor active,
        own vehicle), then the day is created under the BD → vehicle locks with its opening snapshot taken before any
        item is applied (DEC-113 P-13). Idempotent: an existing own day is returned."""
        bd = self.env['dist.business.day'].search([('id', '=', bd_id or 0), ('company_id', '=', distributor.company_id.id)])
        if not bd or bd.state != 'open':
            raise DistSyncError('DAY_NOT_OPEN', _('The Business Day is not open.'))
        Day = self.env['dist.distributor.day']
        day = Day.search([('distributor_id', '=', distributor.id), ('business_day_id', '=', bd.id)], limit=1)
        if day:
            return day
        if distributor.account_state != 'active' or not distributor.active:
            raise DistSyncError('ACCOUNT_NOT_ACTIVE', _('Your account is not active.'))
        if not distributor.vehicle_id:
            raise DistSyncError('NO_VEHICLE', _('No vehicle is assigned to you. Contact your supervisor.'))
        try:
            day = Day.sudo()._dist_ensure(distributor.sudo(), bd.sudo())   # SE-28: this distributor and BD only
        except UserError:
            bd.invalidate_recordset()
            distributor.invalidate_recordset()
            if bd.state != 'open':
                raise DistSyncError('DAY_NOT_OPEN', _('The Business Day is not open.'))
            if not distributor.vehicle_id:
                raise DistSyncError('NO_VEHICLE', _('No vehicle is assigned to you. Contact your supervisor.'))
            raise DistSyncError('ACCOUNT_NOT_ACTIVE', _('Your account is not active.'))
        return Day.browse(day.id)

    @api.model
    def _api_start_day(self, caller, bd_id):
        """INT-API-07 (kept, not called by the app: DEC-113 P-13)."""
        try:
            day = self._se28_ensure_day(caller['distributor'], bd_id)
        except DistSyncError as exc:
            raise DistApiError(422, exc.code, exc.args[0].split(': ', 1)[-1])
        return {'data': {'id': day.id, 'state': day.state}}

    # ================================================================== G-SYNC
    @api.model
    def _api_sync(self, caller, items):
        """INT-API-16 / NFR-REL-01 (DEC-113 P-05): stable order (type, sale/collection date, request position); each item in its
        own savepoint; one SE-26 log row per item outside it; results tied to the item's client UUID."""
        indexed = list(enumerate(items))
        indexed.sort(key=lambda p: (TYPE_ORDER[p[1]['type']], p[1].get('date_sale') or p[1].get('date_collected') or '',
                                    p[0]))
        results = {}
        for position, item in indexed:
            result = self._api_sync_item(caller, item)
            business_day = self.env['dist.business.day']
            if isinstance(item.get('business_day_id'), int):
                business_day = business_day.search([('id', '=', item['business_day_id'])])
            self.env['dist.sync.log']._se26_write(caller['device'], caller['distributor'], item, result['status'],
                                                  result.get('error_code'), result.get('error_message'), business_day)
            results[position] = result
        self._se27_heartbeat(caller['device'])
        return {'data': {'results': [results[i] for i in range(len(items))]}}

    @api.model
    def _api_sync_item(self, caller, item):
        result = {'client_uuid': item['client_uuid'], 'type': item['type'], 'status': 'accepted', 'server_id': None,
                  'name': None, 'error_code': None, 'error_message': None, 'error_field': None, 'warning': None}
        handler = getattr(self, '_api_item_%s' % item['type'])
        try:
            with self.env.cr.savepoint():
                result.update(handler(caller, item))
        except DistSyncError as exc:
            result.update(status='rejected', error_code=exc.code, error_message=exc.args[0].split(': ', 1)[-1],
                          error_field=exc.field)
        except IntegrityError:
            # D-08 backstop (DEC-113 P-07): a client UUID already used by a record this caller cannot see. Nothing
            # about that record is disclosed and it is never reported as a duplicate.
            result.update(status='rejected', error_code='NOT_FOUND', error_message=_('The item cannot be accepted.'))
        except OperationalError:
            raise                                   # lock timeout / serialization: the whole request retries (D-09)
        except (AccessError, MissingError):
            result.update(status='rejected', error_code='NOT_FOUND', error_message=_('The record is not available.'))
        except (UserError, ValidationError) as exc:
            result.update(status='rejected', error_code='SERVER_ERROR', error_message=str(exc.args[0] if exc.args else exc))
        return result

    @api.model
    def _api_own(self, model, client_uuid, extra=None):
        return self.env[model].search([('client_uuid', '=', client_uuid)] + (extra or []), limit=1)

    @api.model
    def _api_item_retailer(self, caller, item):
        """INT-API-15 / SM-07-T02 (DEC-113 P-12): only through this service, in the caller's region, mode
        ``office_and_app``; the proposal is ``to_approve`` with the SE-31 activity for the scoped supervisors."""
        distributor = caller['distributor']
        existing = self.env['dist.retailer'].with_context(active_test=False).search(
            [('client_uuid', '=', item['client_uuid']), ('created_by_distributor_id', '=', distributor.id)], limit=1)
        if existing:
            return {'status': 'duplicate', 'server_id': existing.id, 'name': existing.display_name, 'ref': existing.ref}
        company = distributor.company_id
        if company.dist_retailer_creation_mode != 'office_and_app':            # BR-45
            raise DistSyncError('RETAILER_CREATION_DISABLED', _('New retailers are created by the office.'))
        ref = self.env['ir.sequence'].sudo().with_company(company).next_by_code('dist.retailer')   # SE-30
        currency = company.sudo().dist_pricelist_id.currency_id or company.currency_id   # SEC-R4
        Retailer = self.env['dist.retailer']
        retailer = Retailer._dist_system().with_context(dist_api_proposal=True).create({
            'name': item['name'], 'shop_name': item['shop_name'], 'phone': item['phone'],
            'address': item.get('address'), 'latitude': item.get('lat') or 0.0, 'longitude': item.get('lng') or 0.0,
            'region_id': distributor.region_id.id, 'approval_state': 'to_approve', 'created_by_type': 'distributor',
            'created_by_distributor_id': distributor.id, 'client_uuid': item['client_uuid'], 'ref': ref,
            'currency_id': currency.id, 'company_id': company.id})
        warning = 'DUPLICATE_PHONE' if retailer.duplicate_phone_ids else None
        users = self.env.ref(SUP).sudo().users.filtered(   # SE-31
            lambda u: u.active and not u.share and company in u.company_ids
            and distributor.home_warehouse_id in u.dist_allowed_warehouse_ids)
        self._se31_activity(retailer, SUP, _('Retailer to approve'),
                            _('Distributor %(d)s proposed the retailer %(r)s.', d=distributor.display_name,
                              r=retailer.display_name), users=users)
        return {'server_id': retailer.id, 'name': retailer.display_name, 'ref': retailer.ref, 'warning': warning}

    @api.model
    def _api_item_pre_invoice(self, caller, item):
        """INT-API-12 / SM-03-T01/T02 through the staged service, as the caller."""
        distributor = caller['distributor']
        existing = self._api_own('dist.pre.invoice', item['client_uuid'])
        if existing:
            return {'status': 'duplicate', 'server_id': existing.id, 'name': existing.name, 'state': existing.state}
        day = self._se28_ensure_day(distributor, item.get('business_day_id'))
        retailer_id = item.get('retailer_id')
        if not retailer_id and item.get('retailer_client_uuid'):
            retailer_id = self.env['dist.retailer'].with_context(active_test=False).search(
                [('client_uuid', '=', item['retailer_client_uuid']), ('created_by_distributor_id', '=', distributor.id)],
                limit=1).id
        if not retailer_id or not self.env['dist.retailer'].with_context(active_test=False).search([('id', '=', retailer_id)]):
            raise DistSyncError('RETAILER_NOT_ALLOWED', _('The retailer is not available for this distributor.'))
        vals = {'client_uuid': item['client_uuid'], 'retailer_id': retailer_id, 'date_sale': parse_utc(item['date_sale']),
                'lines': item['lines'], 'amount_paid_at_sale': item.get('amount_paid_at_sale') or 0.0,
                'receipt_number': item.get('receipt_number'), 'lat': item.get('lat'), 'lng': item.get('lng'),
                'gps_accuracy': item.get('gps_accuracy'), 'cancelled': item.get('cancelled')}
        record = self.env['dist.pre.invoice']._dist_create_from_sync(day, vals)
        return {'status': self._api_new_or_duplicate(record), 'server_id': record.id, 'name': record.name,
                'state': record.state}

    @api.model
    def _api_item_pre_invoice_cancel(self, caller, item):
        """INT-API-13 / SM-03-T05 with D-08 idempotency (DEC-113 P-07). Order: own pre-invoice (NOT_FOUND) → locks →
        same action on the same record (duplicate) → UUID of another record (NOT_FOUND, nothing disclosed) →
        already cancelled (ALREADY_CANCELLED) → day open (DAY_LOCKED) → collections (HAS_COLLECTIONS) → reason."""
        PreInvoice = self.env['dist.pre.invoice']
        invoice = PreInvoice.search([('client_uuid', '=', item['pre_invoice_client_uuid'])], limit=1)
        if not invoice:
            raise DistSyncError('NOT_FOUND', _('The pre-invoice is not available.'))
        day = invoice.distributor_day_id
        day.vehicle_id._dist_lock_van()
        day._dist_lock_versioned()
        invoice._dist_lock()
        if invoice.cancel_client_uuid == item['client_uuid']:
            return {'status': 'duplicate', 'server_id': invoice.id, 'name': invoice.name, 'state': invoice.state}
        if PreInvoice.search_count([('cancel_client_uuid', '=', item['client_uuid'])]):
            raise DistSyncError('NOT_FOUND', _('The item cannot be accepted.'))
        if invoice.state == 'cancelled':
            raise DistSyncError('ALREADY_CANCELLED', _('The pre-invoice %s is already cancelled.', invoice.name))
        if day.state != 'open':
            raise DistSyncError('DAY_LOCKED', _('The distributor-day %s no longer accepts transactions.', day.name))
        reason = self.env['dist.cancel.reason'].search([('id', '=', item.get('reason_id') or 0)])
        if not reason:
            raise DistSyncError('INVALID_REASON', _('Choose an active cancellation reason.'))
        invoice.sudo()._dist_cancel(reason, item.get('note'), 'distributor')        # SE-29: this pre-invoice only
        invoice.sudo()._dist_system().write({'cancel_client_uuid': item['client_uuid']})   # SE-29
        return {'server_id': invoice.id, 'name': invoice.name, 'state': 'cancelled'}

    @api.model
    def _api_item_collection(self, caller, item):
        """INT-API-14 / SM-05-T01 (DEC-112): own sale by id, client UUID or reference; another seller's debt only by
        its reference through SE-32; recorded on the collector's own Open day of the collection BD."""
        distributor = caller['distributor']
        existing = self._api_own('dist.collection', item['client_uuid'])
        if existing:
            return {'status': 'duplicate', 'server_id': existing.id, 'name': existing.name}
        day = self._se28_ensure_day(distributor, item.get('business_day_id'))
        PreInvoice = self.env['dist.pre.invoice']
        vals = {'client_uuid': item['client_uuid'], 'amount': item['amount'],
                'date_collected': parse_utc(item['date_collected']), 'lat': item.get('lat'), 'lng': item.get('lng'),
                'gps_accuracy': item.get('gps_accuracy')}
        own = PreInvoice.browse()
        if item.get('pre_invoice_id'):
            own = PreInvoice.search([('id', '=', item['pre_invoice_id']), ('distributor_id', '=', distributor.id)])
        elif item.get('pre_invoice_client_uuid'):
            own = PreInvoice.search([('client_uuid', '=', item['pre_invoice_client_uuid']),
                                     ('distributor_id', '=', distributor.id)])
        elif item.get('debt_ref'):
            own = PreInvoice.search([('dist_debt_ref', '=', item['debt_ref']), ('distributor_id', '=', distributor.id)])
            if not own:
                vals['debt_ref'] = item['debt_ref']
        if own:
            vals['pre_invoice_id'] = own.id
        elif not vals.get('debt_ref'):
            raise DistSyncError('NOT_FOUND', _('The pre-invoice is not available for this distributor.'))
        record = self.env['dist.collection']._dist_create_from_sync(day, vals)
        return {'status': self._api_new_or_duplicate(record), 'server_id': record.id, 'name': record.name}

    @api.model
    def _api_new_or_duplicate(self, record):
        """A record the staged service found under the lock (not created in this transaction) is a duplicate."""
        return 'accepted' if record.create_date == self.env.cr.now() else 'duplicate'
