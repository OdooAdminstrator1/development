"""INT-API-G1 … G10 / INT-API-01 … 19: the mobile API routes under ``/dist/api/v1`` (DEC-113). Controllers only parse,
run the pipeline stages in order and serialize (NFR-MNT-02); every decision is in ``dist.api``.

Stages (DEC-113 P-01): 1 HTTPS → 2 body schema → 3 app version → 4 (login: SE-21 + standard authentication | other
calls: SE-33 token lookup) → 5 identity switch → 5b caller checks → 6 first-login gate → 7 endpoint. Before stage 5
the request runs with no user and only SE-21 and SE-33 touch records. Stage 3 reads the published API parameter
``dist_van_sales.api_min_app_version`` (configuration, no record data). Messages before stage 5 are in English; the
app keys on the codes."""
import json
import time

from psycopg2 import OperationalError

from odoo import _, http
from odoo.http import request

from ..models.dist_api import MAX_ITEMS, TYPE_ORDER, DistApiError, parse_utc
from ..models.dist_common import API_DEADLINE_SECONDS, API_LOCK_WAIT_SECONDS, DistServerBusy
from ..models.ir_http import RETRYABLE, api_response

BASE = '/dist/api/v1'
ROUTE = {'type': 'http', 'auth': 'none', 'csrf': False, 'save_session': False}


# ---------------------------------------------------------------------------- stage 2: body schema
def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _is_str(v, required=True, size=500):
    if v is None:
        return not required
    return isinstance(v, str) and (bool(v.strip()) or not required) and len(v) <= size


def _is_dt(v, required=True):
    if v is None:
        return not required
    try:
        parse_utc(v)
        return True
    except ValueError:
        return False


def _opt(v, check):
    return v is None or check(v)


def _check_login(p):
    if not (_is_str(p.get('login')) and _is_str(p.get('password'), size=200) and _is_str(p.get('device_uid'), size=100)):
        return 'login'
    for key in ('device_model', 'os_version', 'app_version'):
        if not _is_str(p.get(key), required=False, size=100):
            return key


def _check_change_password(p):
    for key in ('old_password', 'new_password'):
        if not _is_str(p.get(key), size=200):
            return key


def _check_heartbeat(p):
    if not _opt(p.get('unsynced_count'), lambda v: _is_int(v) and v >= 0):
        return 'unsynced_count'
    if not _is_dt(p.get('last_local_change'), required=False):
        return 'last_local_change'
    if not _is_str(p.get('app_version'), required=False, size=100):
        return 'app_version'
    if not _opt(p.get('battery'), _is_num):
        return 'battery'


def _check_gps(item):
    for key in ('lat', 'lng', 'gps_accuracy'):
        if not _opt(item.get(key), _is_num):
            return key


def _check_item(item):
    kind = item.get('type')
    if kind == 'retailer':
        for key in ('name', 'shop_name', 'phone'):
            if not _is_str(item.get(key)):
                return key
        if not _is_str(item.get('address'), required=False, size=2000):
            return 'address'
        return _check_gps(item)
    if kind == 'pre_invoice':
        if not _is_int(item.get('business_day_id')):
            return 'business_day_id'
        if not (_is_int(item.get('retailer_id')) or _is_str(item.get('retailer_client_uuid'), size=100)):
            return 'retailer_id'
        if not _is_dt(item.get('date_sale')):
            return 'date_sale'
        lines = item.get('lines')
        if not isinstance(lines, list) or len(lines) > 500:
            return 'lines'
        for line in lines:
            if not (isinstance(line, dict) and _is_int(line.get('product_id')) and _opt(line.get('packaging_id'), _is_int)
                    and _is_num(line.get('qty_entered')) and _is_num(line.get('price_unit_base'))):
                return 'lines'
        if not _opt(item.get('amount_paid_at_sale'), _is_num):
            return 'amount_paid_at_sale'
        if not _is_str(item.get('receipt_number'), required=False, size=100):
            return 'receipt_number'
        cancelled = item.get('cancelled')
        if cancelled is not None and not (isinstance(cancelled, dict) and _is_int(cancelled.get('reason_id'))
                                          and _is_str(cancelled.get('note'), required=False, size=2000)):
            return 'cancelled'
        return _check_gps(item)
    if kind == 'pre_invoice_cancel':
        if not _is_str(item.get('pre_invoice_client_uuid'), size=100):
            return 'pre_invoice_client_uuid'
        if not _is_int(item.get('reason_id')):
            return 'reason_id'
        if not _is_str(item.get('note'), required=False, size=2000):
            return 'note'
        return None
    if kind == 'collection':
        if not _is_int(item.get('business_day_id')):
            return 'business_day_id'
        if not (_is_int(item.get('pre_invoice_id')) or _is_str(item.get('pre_invoice_client_uuid'), size=100)
                or _is_str(item.get('debt_ref'), size=40)):
            return 'pre_invoice_id'
        if not _is_num(item.get('amount')):
            return 'amount'
        if not _is_dt(item.get('date_collected')):
            return 'date_collected'
        return _check_gps(item)
    return 'type'


def _check_sync(p):
    items = p.get('items')
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_ITEMS:
        return 'items'
    for index, item in enumerate(items):
        if not isinstance(item, dict) or item.get('type') not in TYPE_ORDER or not _is_str(item.get('client_uuid'), size=100):
            return 'items[%s]' % index
        field = _check_item(item)
        if field:
            return 'items[%s].%s' % (index, field)


# ---------------------------------------------------------------------------- stages 1 and 3
def _lang():
    header = (request.httprequest.headers.get('Accept-Language') or '').strip().lower()
    code = 'ar_001' if header.startswith('ar') else 'en_US'
    return code if request.env['res.lang']._lang_get(code) else 'en_US'


def _version_tuple(text):
    parts = []
    for part in str(text).strip().split('.'):
        digits = ''.join(ch for ch in part if ch.isdigit())
        if not digits:
            raise ValueError(text)
        parts.append(int(digits))
    return tuple(parts + [0] * (3 - len(parts)))


def _version_ok(header):
    """INT-API-02 / INT-API-G4."""
    minimum = request.env['ir.config_parameter'].sudo().get_param('dist_van_sales.api_min_app_version') or '0'   # INT-API-G4
    try:
        return bool(header) and _version_tuple(header) >= _version_tuple(minimum)
    except ValueError:
        return False


def _error(status, code, message, details=None):
    return api_response(status, {'ok': False, 'error': {'code': code, 'message': message, 'details': details or {}}})


class DistApiController(http.Controller):

    # ------------------------------------------------------------------------ the pipeline
    def _dist_run(self, endpoint, handler=None, schema=None, login=False):
        """NFR-REL-02 / DEC-113 (D-09): a request deadline shared by Odoo's retries; 3 s for any single lock wait; a
        retryable failure after the deadline becomes 503 at once, with nothing committed."""
        now = time.monotonic()
        if getattr(request, '_dist_api_deadline', None) is None:
            request._dist_api_deadline = now + API_DEADLINE_SECONDS
        elif now >= request._dist_api_deadline:
            raise DistServerBusy()
        request.env.cr.execute('SET LOCAL lock_timeout = %s', ['%dms' % int(API_LOCK_WAIT_SECONDS * 1000)])
        try:
            response = self._dist_pipeline(endpoint, handler, schema, login)
            request.env.flush_all()
            return response
        except OperationalError as exc:
            if exc.pgcode in RETRYABLE and time.monotonic() >= request._dist_api_deadline:
                raise DistServerBusy() from exc
            raise

    def _dist_pipeline(self, endpoint, handler, schema, login):
        httpreq = request.httprequest
        if httpreq.scheme != 'https':                                                     # 1 INT-API-G2
            return _error(403, 'HTTPS_REQUIRED', _('The API is available over HTTPS only.'))
        if httpreq.method == 'POST':                                                       # 2 body
            try:
                params = json.loads(httpreq.get_data(as_text=True) or '{}')
            except ValueError:
                return _error(422, 'VALIDATION_ERROR', _('The request body is not valid JSON.'))
            if not isinstance(params, dict):
                return _error(422, 'VALIDATION_ERROR', _('The request body must be a JSON object.'))
        else:
            params = httpreq.args.to_dict()
        field = schema(params) if schema else None
        if field:
            return _error(422, 'VALIDATION_ERROR', _('Invalid or missing field: %s', field), {'field': field})
        if not _version_ok(httpreq.headers.get('X-App-Version')):                          # 3 INT-API-G4
            return _error(426, 'APP_UPDATE_REQUIRED', _('Update the app to continue.'))
        try:
            if login:                                                                      # 4a
                user_id, key = request.env['dist.api']._api_login_authenticate(params['login'], params['password'])
                request.update_env(user=user_id)                                           # 5
                request.update_context(lang=_lang())                                       # INT-API-G5
                out = request.env['dist.api']._api_login_device(key, params)
            else:                                                                          # 4b SE-33
                auth = httpreq.headers.get('Authorization') or ''
                token = auth[7:].strip() if auth[:7].lower() == 'bearer ' else ''
                info = request.env['dist.api']._se33_token_lookup(token, httpreq.headers.get('X-Device-Id'))
                request.update_env(user=info['user_id'])                                   # 5 identity switch
                request.update_context(lang=_lang())                                       # INT-API-G5
                api = request.env['dist.api']
                caller = api._api_caller(info)                                             # 5b
                api._api_gate(caller, endpoint)                                            # 6 INT-API-G10
                out = handler(api, caller, params)                                         # 7
        except DistApiError as exc:
            return _error(exc.status, exc.code, exc.message, exc.details)
        if 'data' in out:
            return api_response(200, {'ok': True, 'data': out['data']})
        return _error(out['status'], out['code'], out['message'], out.get('details'))

    # ------------------------------------------------------------------------ G-AUTH
    @http.route(BASE + '/auth/login', methods=['POST'], **ROUTE)
    def login(self, **kw):
        """INT-API-01."""
        return self._dist_run('login', schema=_check_login, login=True)

    @http.route(BASE + '/auth/change_password', methods=['POST'], **ROUTE)
    def change_password(self, **kw):
        """INT-API-03."""
        return self._dist_run('change_password', lambda api, c, p: api._api_change_password(c, p), _check_change_password)

    @http.route(BASE + '/auth/logout', methods=['POST'], **ROUTE)
    def logout(self, **kw):
        """INT-API-04."""
        return self._dist_run('logout', lambda api, c, p: api._api_logout(c))

    @http.route(BASE + '/me', methods=['GET'], **ROUTE)
    def me(self, **kw):
        """INT-API-05."""
        return self._dist_run('me', lambda api, c, p: api._api_me(c))

    @http.route(BASE + '/heartbeat', methods=['POST'], **ROUTE)
    def heartbeat(self, **kw):
        """INT-API-18."""
        return self._dist_run('heartbeat', lambda api, c, p: api._api_heartbeat(c, p), _check_heartbeat)

    # ------------------------------------------------------------------------ G-READ
    @http.route(BASE + '/business_days', methods=['GET'], **ROUTE)
    def business_days(self, **kw):
        """INT-API-06."""
        return self._dist_run('business_days', lambda api, c, p: api._api_business_days(c))

    @http.route(BASE + '/business_days/<int:bd_id>/start', methods=['POST'], **ROUTE)
    def start_day(self, bd_id, **kw):
        """INT-API-07 (kept in the SRS; the app does not call it, DEC-113 P-13)."""
        return self._dist_run('start_day', lambda api, c, p: api._api_start_day(c, bd_id))

    @http.route(BASE + '/reasons', methods=['GET'], **ROUTE)
    def reasons(self, **kw):
        """INT-API-17."""
        return self._dist_run('reasons', lambda api, c, p: api._api_reasons(c))

    @http.route(BASE + '/van_stock', methods=['GET'], **ROUTE)
    def van_stock(self, **kw):
        """INT-API-11."""
        return self._dist_run('van_stock', lambda api, c, p: api._api_van_stock(c))

    @http.route(BASE + '/catalog', methods=['GET'], **ROUTE)
    def catalog(self, **kw):
        """INT-API-08 (membership or ids, INT-API-G8)."""
        return self._dist_run('catalog', lambda api, c, p: api._api_catalog(c, p))

    @http.route(BASE + '/retailers', methods=['GET'], **ROUTE)
    def retailers(self, **kw):
        """INT-API-09 (membership or ids, INT-API-G8)."""
        return self._dist_run('retailers', lambda api, c, p: api._api_retailers(c, p))

    # ------------------------------------------------------------------------ G-DEBT, G-DOCS, G-SYNC
    @http.route(BASE + '/open_pre_invoices', methods=['GET'], **ROUTE)
    def open_pre_invoices(self, **kw):
        """INT-API-10 (membership by reference or refs)."""
        return self._dist_run('open_pre_invoices', lambda api, c, p: api._api_open_pre_invoices(c, p))

    @http.route(BASE + '/my_documents', methods=['GET'], **ROUTE)
    def my_documents(self, **kw):
        """INT-API-19."""
        return self._dist_run('my_documents', lambda api, c, p: api._api_my_documents(c, p))

    @http.route(BASE + '/sync', methods=['POST'], **ROUTE)
    def sync(self, **kw):
        """INT-API-12 … 16."""
        return self._dist_run('sync', lambda api, c, p: api._api_sync(c, p['items']), _check_sync)
