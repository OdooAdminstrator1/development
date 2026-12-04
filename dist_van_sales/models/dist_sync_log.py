"""M-18 ``dist.sync.log`` and SE-26 ``api.write_sync_log`` (INT-API-16, NFR-AUD-03, FR-MON-04, DEC-113 P-01)."""
import json

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

SUP = 'dist_van_sales.group_dist_supervisor'
ADM = 'dist_van_sales.group_dist_admin'

TX_TYPES = [('retailer', 'Retailer'), ('pre_invoice', 'Pre-invoice'), ('pre_invoice_cancel', 'Pre-invoice cancel'),
            ('collection', 'Collection')]

# DEC-113 P-01 / NFR-SEC-03 / NFR-AUD-03: the stored payload keeps only the documented fields of each item type (INT-API-12 … 15).
# Credentials, tokens, headers and any unexpected field are never stored, whatever the result.
PAYLOAD_FIELDS = {
    'retailer': ('type', 'client_uuid', 'name', 'shop_name', 'phone', 'address', 'lat', 'lng'),
    'pre_invoice': ('type', 'client_uuid', 'business_day_id', 'retailer_id', 'retailer_client_uuid', 'date_sale',
                    'lines', 'amount_paid_at_sale', 'receipt_number', 'lat', 'lng', 'gps_accuracy', 'cancelled'),
    'pre_invoice_cancel': ('type', 'client_uuid', 'pre_invoice_client_uuid', 'reason_id', 'note'),
    'collection': ('type', 'client_uuid', 'business_day_id', 'pre_invoice_id', 'pre_invoice_client_uuid', 'debt_ref',
                   'amount', 'date_collected', 'lat', 'lng', 'gps_accuracy'),
}
LINE_FIELDS = ('product_id', 'packaging_id', 'qty_entered', 'price_unit_base')
CANCELLED_FIELDS = ('reason_id', 'note')
_SCALARS = (str, int, float, bool, type(None))


def _scalar(value):
    if isinstance(value, str):
        return value[:500]
    return value if isinstance(value, _SCALARS) else None


def dist_sync_payload(item):
    """The documented fields of ``item`` only, scalars only, strings capped (DEC-113 P-01)."""
    if not isinstance(item, dict):
        return {}
    allowed = PAYLOAD_FIELDS.get(item.get('type'), ('type', 'client_uuid'))
    out = {}
    for key in allowed:
        if key not in item:
            continue
        value = item[key]
        if key == 'lines':
            value = [{k: _scalar(line.get(k)) for k in LINE_FIELDS if k in line}
                     for line in (value if isinstance(value, list) else [])[:500] if isinstance(line, dict)]
        elif key == 'cancelled':
            value = {k: _scalar(value.get(k)) for k in CANCELLED_FIELDS if k in value} if isinstance(value, dict) else None
        else:
            value = _scalar(value)
        out[key] = value
    return out


class DistSyncLog(models.Model):
    _name = 'dist.sync.log'
    _description = 'Distribution sync log'
    _order = 'received_on desc, id desc'

    device_id = fields.Many2one('dist.device', required=True, readonly=True, index=True, ondelete='restrict')
    distributor_id = fields.Many2one('dist.distributor', required=True, readonly=True, index=True, ondelete='restrict')
    business_day_id = fields.Many2one('dist.business.day', readonly=True, index=True, ondelete='restrict')
    client_uuid = fields.Char(required=True, readonly=True, index=True)
    tx_type = fields.Selection(TX_TYPES, string='Type', required=True, readonly=True)
    result = fields.Selection([('accepted', 'Accepted'), ('duplicate', 'Duplicate'), ('rejected', 'Rejected')],
                              required=True, readonly=True, index=True)
    error_code = fields.Char(readonly=True)
    error_message = fields.Char(readonly=True)
    payload = fields.Text(required=True, readonly=True)
    received_on = fields.Datetime(required=True, readonly=True, index=True)
    resolved = fields.Boolean(readonly=True)
    company_id = fields.Many2one('res.company', required=True, readonly=True, index=True)

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            raise UserError(_('Sync log rows are written only by the API.'))
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su and set(vals) - {'resolved'}:
            raise UserError(_('Sync log rows are read-only; only "Resolved" can be set.'))
        return super().write(vals)

    def unlink(self):
        raise UserError(_('Sync log rows cannot be deleted.'))

    @api.model
    def _se26_write(self, device, distributor, item, result, error_code=None, error_message=None, business_day=None):
        """SE-26 ``api.write_sync_log``: one row for this request's item; the payload keeps only the documented
        fields of its type (DEC-113 P-01)."""
        values = {
            'device_id': device.id, 'distributor_id': distributor.id, 'company_id': distributor.company_id.id,
            'business_day_id': business_day.id if business_day else False,
            'client_uuid': str(item.get('client_uuid') or '')[:100] if isinstance(item, dict) else '',
            'tx_type': item.get('type') if isinstance(item, dict) and item.get('type') in PAYLOAD_FIELDS else 'pre_invoice',
            'result': result, 'error_code': error_code or False, 'error_message': (error_message or '')[:500] or False,
            'payload': json.dumps(dist_sync_payload(item), ensure_ascii=False, sort_keys=True),
            'received_on': fields.Datetime.now(),
        }
        record = self.sudo().create(values)   # SE-26: this row only
        return record

    def action_mark_resolved(self):
        """FR-MON-04: SUP (and ADM) mark rejected items as handled."""
        self._dist_check_groups_resolve()
        self.filtered(lambda r: r.result == 'rejected').write({'resolved': True})
        return True

    def _dist_check_groups_resolve(self):
        user = self.env.user
        if not (user.has_group(SUP) or user.has_group(ADM)):
            raise AccessError(_('Only a Supervisor or a Distribution Admin can resolve sync log rows.'))
        self.check_access_rights('write')
        self.check_access_rule('write')
