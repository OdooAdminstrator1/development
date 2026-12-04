"""NFR-REL-02 / DEC-113 (D-09): the final answer of an API request that Odoo's request layer could not complete.

``odoo.service.model.retrying`` re-raises after its last attempt, and the module's ``DistServerBusy`` is raised once the
request deadline has passed; both reach ``_handle_error`` after the cursor was rolled back, so nothing of the request is
committed. Only ``/dist/api/v1/`` paths are concerned; every other path keeps the standard handling."""
import logging
from datetime import datetime

from psycopg2 import OperationalError, errorcodes
from werkzeug.exceptions import HTTPException

from odoo import _, models
from odoo.http import request

from .dist_common import API_DEADLINE_SECONDS, DistServerBusy

_logger = logging.getLogger(__name__)

API_PREFIX = '/dist/api/v1/'
RETRYABLE = (errorcodes.LOCK_NOT_AVAILABLE, errorcodes.SERIALIZATION_FAILURE, errorcodes.DEADLOCK_DETECTED)


def api_response(status, body):
    body = dict(body, server_time=datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ'))
    return request.make_json_response(body, status=status)


class IrHttp(models.AbstractModel):
    _inherit = 'ir.http'

    @classmethod
    def _handle_error(cls, exception):
        """INT-API-G6 envelope for API paths: 503 ``SERVER_BUSY`` after the deadline or the last retry; otherwise 500
        ``SERVER_ERROR`` without details. Other paths: standard behaviour (``super()``)."""
        if not (request and request.httprequest.path.startswith(API_PREFIX)):
            return super()._handle_error(exception)
        if isinstance(exception, DistServerBusy) or (
                isinstance(exception, OperationalError) and exception.pgcode in RETRYABLE):
            return api_response(503, {'ok': False, 'error': {
                'code': 'SERVER_BUSY', 'message': _('The server is busy. Your data is kept; it will be sent again.'),
                'details': {'retry_after': int(API_DEADLINE_SECONDS)}}})
        if isinstance(exception, HTTPException) and exception.code:
            code = 'NOT_FOUND' if exception.code == 404 else 'VALIDATION_ERROR'
            return api_response(exception.code, {'ok': False, 'error': {'code': code, 'message': exception.name,
                                                                        'details': {}}})
        _logger.exception('API request failed: %s', request.httprequest.path)
        return api_response(500, {'ok': False, 'error': {
            'code': 'SERVER_ERROR', 'message': _('Unexpected server error.'), 'details': {}}})
