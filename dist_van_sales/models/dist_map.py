"""Step 8 map (FR-MAP-01/02/03, SDD-13, FR-UI-05): data for the OWL client action ``dist_van_sales.map``.

* Only GPS stamps already stored on pre-invoices and collections are returned (no tracks, no geocoding; FR-MAP-03).
* Scope is enforced on the server before any point leaves it: the records are searched **as the caller**, so the
  warehouse rules (RR-04a / RR-05 / RR-05r) and the company rule apply; the screen is for SUP, ADM and AUD (Part 09).
* Filters: Business Day, distributor, region, type (pre-invoice / collection). Records without coordinates are only
  counted, never placed.
"""
from odoo import _, api, fields, models
from odoo.exceptions import AccessError

SUP = 'dist_van_sales.group_dist_supervisor'
AUD = 'dist_van_sales.group_dist_auditor'
ATTRIBUTION = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
MAX_POINTS = 5000


class DistMap(models.AbstractModel):
    _name = 'dist.map'
    _description = 'Distribution map data'

    @api.model
    def _dist_check_map_caller(self):
        if not (self.env.user.has_group(SUP) or self.env.user.has_group(AUD)):
            raise AccessError(_('The map is available to Supervisors, Distribution Admins and Auditors.'))

    @api.model
    def dist_map_options(self):
        """Filter choices the caller can read, today's Business Day as default, tile URL and attribution."""
        self._dist_check_map_caller()
        BusinessDay = self.env['dist.business.day']
        today = BusinessDay.search([('company_id', '=', self.env.company.id)], order='date desc', limit=1)
        return {
            'business_days': [{'id': bd.id, 'name': bd.name} for bd in BusinessDay.search([], order='date desc', limit=60)],
            'distributors': [{'id': d.id, 'name': d.display_name} for d in self.env['dist.distributor'].search([])],
            'regions': [{'id': r.id, 'name': r.display_name} for r in self.env['dist.region'].search([])],
            'default_business_day_id': today.id or False,
            'tile_url': self._dist_tile_url(),
            'attribution': ATTRIBUTION,
        }

    @api.model
    def _dist_tile_url(self):
        """SDD-13 / Part 07 ``dist_van_sales.map_tile_url``. ``ir.config_parameter`` is readable by Settings
        administrators only; the map reads this one fixed, non-secret key through the standard parameter cache
        (``_get_param``, private API listed in README section IG-09) instead of an elevated read (FR-SEC-05, DEC-116 D-23)."""
        return self.env['ir.config_parameter']._get_param('dist_van_sales.map_tile_url') or             'https://tile.openstreetmap.org/{z}/{x}/{y}.png'

    @api.model
    def dist_map_points(self, business_day_id=False, distributor_id=False, region_id=False, kind=False):
        """FR-MAP-01/02: points of the caller-readable records matching the filters, plus the number of matching
        records without coordinates."""
        self._dist_check_map_caller()
        has_gps = ['|', ('latitude', '!=', 0), ('longitude', '!=', 0)]
        points, missing = [], 0
        if kind in (False, 'pre_invoice'):
            domain = [('state', '!=', 'cancelled')]
            if business_day_id:
                domain.append(('business_day_id', '=', business_day_id))
            if distributor_id:
                domain.append(('distributor_id', '=', distributor_id))
            if region_id:
                domain.append(('region_id', '=', region_id))
            Invoice = self.env['dist.pre.invoice']
            missing += Invoice.search_count(domain + ['&', ('latitude', '=', 0), ('longitude', '=', 0)])
            for inv in Invoice.search(domain + has_gps, limit=MAX_POINTS, order='date_sale desc'):
                points.append(self._dist_point('pre_invoice', inv, inv.amount_total, inv.date_sale))
        if kind in (False, 'collection'):
            domain = [('state', '!=', 'cancelled')]
            if business_day_id:
                domain.append(('business_day_id', '=', business_day_id))
            if distributor_id:
                domain.append(('distributor_id', '=', distributor_id))
            if region_id:
                domain.append(('pre_invoice_id.region_id', '=', region_id))
            Collection = self.env['dist.collection']
            missing += Collection.search_count(domain + ['&', ('latitude', '=', 0), ('longitude', '=', 0)])
            for col in Collection.search(domain + has_gps, limit=MAX_POINTS, order='date_collected desc'):
                points.append(self._dist_point('collection', col, col.amount, col.date_collected))
        return {'points': points, 'missing': missing}

    @api.model
    def _dist_point(self, kind, record, amount, when):
        currency = record.currency_id
        return {
            'kind': kind, 'model': record._name, 'id': record.id, 'name': record.name,
            'retailer': record.retailer_id.display_name or '',
            'amount': amount, 'amount_display': '%s %s' % (currency.round(amount), currency.symbol or currency.name),
            'time': fields.Datetime.to_string(fields.Datetime.context_timestamp(self, when)) if when else '',
            'lat': record.latitude, 'lng': record.longitude,
        }


class DistPreInvoiceMapLink(models.Model):
    _inherit = 'dist.pre.invoice'

    def action_open_in_map(self):
        """FR-SAL-08: open the map centred on this pre-invoice's GPS stamp (map roles only, the button is not shown
        to others and the map refuses them on the server)."""
        self.ensure_one()
        self.env['dist.map']._dist_check_map_caller()
        return {'type': 'ir.actions.client', 'tag': 'dist_van_sales.map', 'name': _('Map'),
                'params': {'focus': {'model': self._name, 'id': self.id, 'lat': self.latitude, 'lng': self.longitude,
                                     'business_day_id': self.business_day_id.id}}}
