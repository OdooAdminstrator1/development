"""Step 8 map (FR-MAP-01/02/03, SDD-13, FR-UI-05): server scope, filters, missing coordinates, roles, tile URL,
bundled library; browser flows in English and Arabic with local test tiles and with unavailable tiles."""
import os

from odoo.exceptions import AccessError
from odoo.tests import tagged

from .test_step5 import Step5Common
from .test_ui_operations import _UiOpsBase

MODULE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@tagged('post_install', '-at_install')
class TestMapData(Step5Common):

    def _gps(self, record, lat, lng):
        record._dist_system().write({'latitude': lat, 'longitude': lng})       # FIXTURE-ONLY (sent by the app, Step 7)

    def setUp(self):
        super().setUp()
        self.inv = self._sale(1)
        self._gps(self.inv, 33.51, 36.29)
        self.no_gps = self._sale(1)
        self.col = self._collect(self.inv, self.price_a / 2)
        self._gps(self.col, 33.52, 36.30)
        self.day2 = self.env['dist.distributor.day'].with_user(self.adm).create({'business_day_id': self.bd.id, 'distributor_id': self.d2.id})
        self.env['stock.quant']._update_available_quantity(self.prod_a, self.v2.location_id, 2)
        self.inv2 = self._sale(1, day=self.day2, retailer=self.rt_r2)
        self._gps(self.inv2, 34.80, 38.99)

    def _points(self, user, **filters):
        result = self.env['dist.map'].with_user(user).dist_map_points(**filters)
        return {(p['model'], p['id']) for p in result['points']}, result['missing']

    def test_scope_on_server(self):
        """FR-MAP-01 + RR-04a: a WH1 supervisor receives only WH1 points; a WH2 supervisor only WH2; ADM and AUD all.
        Records without coordinates are counted, not placed."""
        wh1 = {('dist.pre.invoice', self.inv.id), ('dist.collection', self.col.id)}
        wh2 = {('dist.pre.invoice', self.inv2.id)}
        self.assertEqual(self._points(self.sup), (wh1, 1))
        self.assertEqual(self._points(self.sup2), (wh2, 0))
        for user in (self.adm, self.aud):
            self.assertEqual(self._points(user)[0], wh1 | wh2, user.login)
        for user in (self.whk, self.csh, self.acc):
            with self.assertRaises(AccessError):
                self.env['dist.map'].with_user(user).dist_map_points()
            with self.assertRaises(AccessError):
                self.env['dist.map'].with_user(user).dist_map_options()

    def test_filters_and_popup_data(self):
        """FR-MAP-01 filters (Business Day, distributor, region, type) and FR-MAP-02 popup fields; cancelled excluded."""
        action = self.inv.with_user(self.sup).action_open_in_map()
        self.assertEqual((action['tag'], action['params']['focus']['id'], action['params']['focus']['lat']),
                         ('dist_van_sales.map', self.inv.id, 33.51))
        with self.assertRaises(AccessError):
            self.inv.with_user(self.whk).action_open_in_map()
        self.assertEqual(self._points(self.adm, kind='collection')[0], {('dist.collection', self.col.id)})
        self.assertEqual(self._points(self.adm, distributor_id=self.d2.id)[0], {('dist.pre.invoice', self.inv2.id)})
        self.assertEqual(self._points(self.adm, region_id=self.inv2.region_id.id, kind='pre_invoice')[0], {('dist.pre.invoice', self.inv2.id)})
        self.assertEqual(self._points(self.adm, business_day_id=self.bd.id)[0],
                         {('dist.pre.invoice', self.inv.id), ('dist.collection', self.col.id), ('dist.pre.invoice', self.inv2.id)})
        point = next(p for p in self.env['dist.map'].with_user(self.sup).dist_map_points()['points'] if p['id'] == self.inv.id)
        self.assertEqual((point['name'], point['retailer'], point['amount'], point['lat'], point['lng'], point['kind']),
                         (self.inv.name, self.inv.retailer_id.display_name, self.inv.amount_total, 33.51, 36.29, 'pre_invoice'))
        self.assertTrue(point['time'])
        cancelled = self._sale(1)
        self._gps(cancelled, 33.5, 36.2)
        self._cancel(cancelled)
        self.assertNotIn(('dist.pre.invoice', cancelled.id), self._points(self.adm)[0])

    def test_options_tile_url_and_no_tracks(self):
        """SDD-13 / Part 07: the configurable tile URL and the attribution reach a supervisor without Settings
        rights; FR-MAP-03: location fields exist only on pre-invoices, collections and retailers; the library is
        bundled with its license and checksums."""
        self.env['ir.config_parameter'].set_param('dist_van_sales.map_tile_url', '/local/{z}/{x}/{y}.png')
        options = self.env['dist.map'].with_user(self.sup).dist_map_options()
        self.assertEqual(options['tile_url'], '/local/{z}/{x}/{y}.png')
        self.assertIn('OpenStreetMap', options['attribution'])
        self.assertIn(self.bd.id, [b['id'] for b in options['business_days']])
        models = {name for name in self.env.registry.models for fname in ('latitude', 'longitude')
                  if getattr(self.env[name]._fields.get(fname), '_module', None) == 'dist_van_sales'}
        self.assertEqual(models, {'dist.pre.invoice', 'dist.collection', 'dist.retailer'})
        lib = os.path.join(MODULE_DIR, 'static', 'lib', 'leaflet')
        for name in ('leaflet.js', 'leaflet.css', 'LICENSE', 'SOURCE.md', 'images/marker-icon.png', 'images/layers.png'):
            self.assertTrue(os.path.exists(os.path.join(lib, name)), name)
        self.assertIn('BSD 2-Clause', open(os.path.join(lib, 'LICENSE'), encoding='utf-8').read())


@tagged('post_install', '-at_install')
class TestUiMap(_UiOpsBase):
    """FR-MAP-01/02, FR-UI-05 in a browser: local test tiles (no network), English and Arabic; unavailable tiles."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        region = cls.vans['a'][1].region_id
        retailer = env['dist.retailer'].create({'name': 'Map shop', 'shop_name': 'Map Shop', 'phone': '0955000222',
                                                'region_id': region.id})
        product = env['product.product'].search([('name', '=', 'UI Water')], limit=1)
        price = env.company.dist_pricelist_id._get_product_price(product, 1.0)
        sync = env['dist.pre.invoice']
        cls.inv = sync._dist_create_from_sync(cls.day, {'client_uuid': 'ui-map-1', 'retailer_id': retailer.id,
                                                        'date_sale': '2026-01-01 08:00:00', 'lat': 33.51, 'lng': 36.29,
                                                        'lines': [{'product_id': product.id, 'qty_entered': 1, 'price_unit_base': price}]})
        sync._dist_create_from_sync(cls.day, {'client_uuid': 'ui-map-2', 'retailer_id': retailer.id,
                                              'date_sale': '2026-01-01 08:05:00',
                                              'lines': [{'product_id': product.id, 'qty_entered': 1, 'price_unit_base': price}]})

    def _map_tour(self, lang, tile_url, tour, shot):
        self.env['ir.config_parameter'].set_param('dist_van_sales.map_tile_url', tile_url)
        self._tour(tour, lang, 'action_dist_map', shot)

    def test_map_en(self):
        self._map_tour('en_US', '/dist_van_sales/static/tests/tiles/tile.png?{z}-{x}-{y}', 'dist_map', 'map')

    def test_map_ar(self):
        self._map_tour('ar_001', '/dist_van_sales/static/tests/tiles/tile.png?{z}-{x}-{y}', 'dist_map', 'map')

    def test_map_tiles_unavailable(self):
        self._map_tour('en_US', '/dist_van_sales/static/tests/tiles/missing-{z}-{x}-{y}.png', 'dist_map_no_tiles', 'map_no_tiles')

    def test_open_in_map(self):
        """FR-SAL-08 / L-VIEW-09: the pre-invoice's "Open in map" opens the map centred on its point."""
        self._tour('dist_open_in_map', 'en_US', 'action_dist_pre_invoice', 'open_in_map', res_id=self.inv.id)
