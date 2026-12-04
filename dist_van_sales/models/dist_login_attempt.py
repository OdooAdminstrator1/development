"""M-20 ``dist.login.attempt`` and SE-21 ``api.login_throttle`` (DEC-113 P-02, D-03, NFR-SEC-04).

The only work done before the caller is known, besides the SE-33 token lookup. Failed logins and wrong current
passwords (after the session was validated) share one limit per login: 5 failures in 15 minutes → 429. Rows hold
an HMAC of the lower-cased login with a system-only secret, never the login or a password."""
import hashlib
import hmac
import secrets
import struct
from datetime import timedelta

from odoo import api, fields, models

from .dist_common import dist_lock_wait

SECRET_KEY = 'dist_van_sales.login_key_secret'
MAX_FAILURES = 5
WINDOW = timedelta(minutes=15)


class DistLoginAttempt(models.Model):
    _name = 'dist.login.attempt'
    _description = 'Distribution API login attempt (technical)'
    _order = 'attempted_on desc, id desc'
    _log_access = False

    login_key = fields.Char(required=True, index=True, readonly=True)
    attempted_on = fields.Datetime(required=True, index=True, readonly=True)
    success = fields.Boolean(readonly=True)

    @api.model
    def _dist_init_secret(self):
        """Install / upgrade: create the system-only HMAC secret once (module data)."""
        params = self.env['ir.config_parameter'].sudo()   # SE-21
        if not params.get_param(SECRET_KEY):
            params.set_param(SECRET_KEY, secrets.token_hex(32))
        return True

    @api.model
    def _dist_key(self, login):
        secret = self.env['ir.config_parameter'].sudo().get_param(SECRET_KEY) or ''   # SE-21
        return hmac.new(secret.encode(), (login or '').strip().lower().encode(), hashlib.sha256).hexdigest()

    @api.model
    def _se21_check(self, login):
        """SE-21: lock the login key for this transaction, then return (key, retry_after seconds or 0)."""
        key = self._dist_key(login)
        dist_lock_wait(self.env.cr)
        # SE-21 serializes the attempts of one login across workers (advisory lock, no row written)
        self.env.cr.execute('SELECT pg_advisory_xact_lock(%s)', [struct.unpack('>q', bytes.fromhex(key[:16]))[0]])
        Attempt = self.sudo()   # SE-21: system-only rows of this key
        now = fields.Datetime.now()
        last_success = Attempt.search([('login_key', '=', key), ('success', '=', True)], limit=1).attempted_on
        since = max(now - WINDOW, last_success) if last_success else now - WINDOW
        failures = Attempt.search([('login_key', '=', key), ('success', '=', False), ('attempted_on', '>', since)],
                                  order='attempted_on asc')
        if len(failures) >= MAX_FAILURES:
            retry = int((failures[0].attempted_on + WINDOW - now).total_seconds()) + 1
            return key, max(retry, 1)
        return key, 0

    @api.model
    def _se21_record(self, key, success):
        """SE-21: one row per evaluated attempt (never when the limit already applied)."""
        self.sudo().create({'login_key': key, 'attempted_on': fields.Datetime.now(), 'success': bool(success)})   # SE-21
        return True

    @api.model
    def _dist_purge(self):
        """Daily cron: rows older than 24 hours are removed."""
        self.sudo().search([('attempted_on', '<', fields.Datetime.now() - timedelta(hours=24))]).unlink()   # SE-21
        return True
