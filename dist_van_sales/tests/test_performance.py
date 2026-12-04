"""NFR-PER-02 load test (Step 9): typical backend list views (≤ 80 records per page) with 200,000 pre-invoices in the
database load in ≤ 3 seconds. Opt-in (tag ``dist_perf``, not part of the standard run): it bulk-copies one real
pre-invoice and its line 200,000 times with SQL inside the test transaction (rolled back), then times the list
requests the web client sends (``web_search_read`` with the list view's fields, plus the pager count) as a scoped
supervisor and as an unscoped admin."""
import logging
import time

from odoo.tests import tagged

from .test_step4 import Step4Common

_logger = logging.getLogger(__name__)
ROWS = 200_000
LIMIT_SECONDS = 3.0


@tagged('-standard', '-at_install', 'post_install', 'dist_perf')
class TestListPerformance(Step4Common):

    def _bulk_copy(self, inv):
        cr = self.env.cr
        self.env.flush_all()
        cr.execute("SELECT column_name FROM information_schema.columns WHERE table_name = 'dist_pre_invoice' "
                   "AND column_name NOT IN ('id', 'name', 'client_uuid', 'dist_debt_ref')")
        cols = ', '.join('"%s"' % r[0] for r in cr.fetchall())
        cr.execute("INSERT INTO dist_pre_invoice (name, client_uuid, dist_debt_ref, %s) "
                   "SELECT 'PI/PERF/' || g, 'perf-' || g, 'REF-PERF' || g, %s "
                   "FROM dist_pre_invoice, generate_series(1, %%s) g WHERE id = %%s" % (cols, cols), [ROWS, inv.id])
        cr.execute("SELECT column_name FROM information_schema.columns WHERE table_name = 'dist_pre_invoice_line' "
                   "AND column_name NOT IN ('id', 'pre_invoice_id')")
        lcols = ', '.join('"%s"' % r[0] for r in cr.fetchall())
        cr.execute("INSERT INTO dist_pre_invoice_line (pre_invoice_id, %s) SELECT p.id, %s FROM dist_pre_invoice p, "
                   "dist_pre_invoice_line l WHERE p.name LIKE 'PI/PERF/%%%%' AND l.pre_invoice_id = %%s" % (lcols, ', '.join('l.' + c for c in lcols.split(', '))),
                   [inv.id])
        cr.execute('ANALYZE dist_pre_invoice; ANALYZE dist_pre_invoice_line')

    def _time_list(self, model, view_xmlid, user, domain=()):
        Model = self.env[model].with_user(user)
        view = self.env.ref(view_xmlid)
        fields_spec = {name: {} for name in Model.get_view(view.id, 'tree')['models'][model]}
        self.env.invalidate_all()
        start = time.perf_counter()
        result = Model.web_search_read(domain=list(domain), specification=fields_spec, limit=80)
        Model.search_count(list(domain), limit=ROWS + 10)
        return time.perf_counter() - start, result['length']

    def test_lists_with_200k_pre_invoices(self):
        inv = self._sale(2)
        self._bulk_copy(inv)
        self.assertGreaterEqual(self.env['dist.pre.invoice'].search_count([]), ROWS)
        measures = []
        for user in (self.sup, self.adm):
            for model, view, domain in (
                    ('dist.pre.invoice', 'dist_van_sales.view_dist_pre_invoice_tree', ()),
                    ('dist.pre.invoice', 'dist_van_sales.view_dist_pre_invoice_tree', (('state', '=', 'synced'),)),
                    ('dist.retailer', 'dist_van_sales.view_dist_retailer_tree', ()),
                    ('dist.distributor.day', 'dist_van_sales.view_dist_distributor_day_tree', ()),
                    ('dist.report.sales', 'dist_van_sales.view_dist_report_sales_tree', ()),
                    ('dist.report.retailer.aging', 'dist_van_sales.view_dist_report_retailer_aging_tree', ())):
                seconds, length = self._time_list(model, view, user, domain)
                measures.append((user.login, model, domain, round(seconds, 3), length))
                _logger.info('NFR-PER-02 %s %s %s: %.3f s for the first page (%s records)', user.login, model, domain, seconds, length)
        for login, model, domain, seconds, _length in measures:
            self.assertLessEqual(seconds, LIMIT_SECONDS, (login, model, domain, seconds))


@tagged('-standard', '-at_install', 'post_install', 'dist_perf')
class TestSyncBatchPerformance(Step4Common):
    """NFR-PER-05: server processing of a 200-item /sync batch (the service behind the route, as the distributor)
    takes at most 10 seconds."""

    def test_200_item_batch(self):
        self.env['stock.quant']._update_available_quantity(self.prod_a, self.v1.location_id, 250)
        self.d1.sudo()._dist_system().write({'account_state': 'active'})
        env = self.env(user=self.d1.user_id)
        caller = {'distributor': env['dist.distributor'].browse(self.d1.id), 'device': env['dist.device'].browse(self.dev_a.id),
                  'user': env.user}
        items = [{'type': 'pre_invoice', 'client_uuid': 'perf-sync-%s' % i, 'business_day_id': self.bd.id,
                  'retailer_id': self.rt1.id, 'date_sale': '2026-11-25T08:00:00Z', 'amount_paid_at_sale': 0.0,
                  'lines': [{'product_id': self.prod_a.id, 'packaging_id': None, 'qty_entered': 1,
                             'price_unit_base': self.price_a}]} for i in range(200)]
        started = time.monotonic()
        results = env['dist.api']._api_sync(caller, items)['data']['results']
        env.flush_all()
        elapsed = time.monotonic() - started
        _logger.info('NFR-PER-05 200-item /sync batch: %.2f s', elapsed)
        self.assertEqual({r['status'] for r in results}, {'accepted'})
        self.assertLessEqual(elapsed, 10.0)


class _BatchShapeCommon(Step4Common):
    """Batches of the NFR-PER-01 / SDD-26 shape (new retailers, sales of 15 lines, collections) sent through the
    service behind /sync as the distributor. No test of its own."""

    LINES = 15

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.c1.dist_retailer_creation_mode = 'office_and_app'
        # FIXTURE-ONLY: a sender address, so the standard e-mail of the SE-31 activities can be rendered as in a
        # configured database (the measurement includes that work)
        cls.d1.user_id.partner_id.email = 'distributor.d1@example.test'
        cls.c1.email = 'office@example.test'
        cls.shape_products = env['product.product'].create([
            {'name': 'Perf study %s' % i, 'type': 'product', 'dist_sold_by_distributors': True, 'list_price': 2.0 + i,
             'company_id': cls.c1.id} for i in range(cls.LINES)])
        for product in cls.shape_products:
            env['stock.quant']._update_available_quantity(product, cls.v1.location_id, 5000)
        pricelist = cls.c1.dist_pricelist_id
        cls.shape_prices = {p.id: pricelist._get_product_price(p, 1.0) for p in cls.shape_products}
        cls.d1.sudo()._dist_system().write({'account_state': 'active'})
        cls.shape_run = cls.last_sales_run = 0

    def _retailer_item(self, run, i):
        return {'type': 'retailer', 'client_uuid': 'shape-%s-rt-%s' % (run, i), 'name': 'Shape %s %s' % (run, i),
                'shop_name': 'Shop %s %s' % (run, i), 'phone': '09%08d' % (31000000 + run * 1000 + i)}

    def _sale_item(self, run, i, lines=None):
        products = self.shape_products[:lines or self.LINES]
        return {'type': 'pre_invoice', 'client_uuid': 'shape-%s-pi-%s' % (run, i), 'business_day_id': self.bd.id,
                'retailer_id': self.rt1.id, 'date_sale': '2026-11-25T08:%02d:00Z' % (i % 60), 'amount_paid_at_sale': 0.0,
                'lines': [{'product_id': p.id, 'packaging_id': None, 'qty_entered': 1, 'price_unit_base': self.shape_prices[p.id]}
                          for p in products]}

    def _collection_item(self, run, i, sale_run, sale_i):
        return {'type': 'collection', 'client_uuid': 'shape-%s-col-%s' % (run, i), 'business_day_id': self.bd.id,
                'pre_invoice_client_uuid': 'shape-%s-pi-%s' % (sale_run, sale_i), 'amount': 1.0,
                'date_collected': '2026-11-25T10:%02d:00Z' % (i % 60)}

    def _send(self, items, label, profile=None):
        """One /sync batch through the service; returns (seconds, queries); every item must be accepted."""
        env = self.env(user=self.d1.user_id)
        caller = {'distributor': env['dist.distributor'].browse(self.d1.id), 'device': env['dist.device'].browse(self.dev_a.id),
                  'user': env.user}
        env.flush_all()
        queries = self.env.cr.sql_log_count
        started = time.monotonic()
        if profile:
            profile.enable()
        results = env['dist.api']._api_sync(caller, items)['data']['results']
        env.flush_all()
        if profile:
            profile.disable()
        elapsed = time.monotonic() - started
        queries = self.env.cr.sql_log_count - queries
        self.assertEqual({r['status'] for r in results}, {'accepted'}, [r for r in results if r['status'] != 'accepted'][:3])
        counts = {t: sum(1 for i in items if i['type'] == t) for t in ('retailer', 'pre_invoice', 'collection')}
        lines = sum(len(i.get('lines', ())) for i in items)
        _logger.info('%s: %s items (%s retailers, %s sales = %s lines, %s collections): %.2f s, %s queries', label,
                     len(items), counts['retailer'], counts['pre_invoice'], lines, counts['collection'], elapsed, queries)
        return elapsed, queries

    def _shape(self, retailers, sales, collections, profile=None):
        type(self).shape_run += 1
        run = self.shape_run
        items = [self._retailer_item(run, i) for i in range(retailers)] + [self._sale_item(run, i) for i in range(sales)]
        if sales:
            type(self).last_sales_run = run
        # collections on this batch's sales, or (a batch without sales) on the sales of the previous batch
        col_run = run if sales else self.last_sales_run
        items += [self._collection_item(run, i, col_run, i) for i in range(collections)]
        return self._send(items, 'B-2 study%s' % (' (profiled)' if profile else ''), profile)[0]

    def _bound_batch(self, collections):
        """DEC-117 B-2: the app's batch at the bound, SDD-26 proportions: 20 new retailers, sales of 15 lines up to
        1,000 sale lines (66 x 15 + one of 10 lines), then collections on those sales."""
        type(self).shape_run += 1
        run = self.shape_run
        items = [self._retailer_item(run, i) for i in range(20)] + [self._sale_item(run, i) for i in range(66)]
        items.append(self._sale_item(run, 66, lines=10))
        items += [self._collection_item(run, i, run, i % 67) if i < 67 else self._collection_item(run, i, run, i - 67)
                  for i in range(collections)]
        self.assertEqual(sum(len(i.get('lines', ())) for i in items), 1000)
        self.assertLessEqual(len(items), 200)
        return items


@tagged('-standard', '-at_install', 'post_install', 'dist_perf')
class TestSyncBatchBound(_BatchShapeCommon):
    """NFR-PER-05 as decided in DEC-117 (B-2, option b): server processing of a representative batch at the app's
    bound (≤ 200 items and ≤ 1,000 sale lines, INT-API-16) takes at most 10 seconds."""

    def test_batch_at_the_bound(self):
        items = self._bound_batch(collections=50)        # the SDD-26 day's 50 collections: 137 items, 1,000 lines
        elapsed, _queries = self._send(items, 'NFR-PER-05 batch at the bound')
        self.assertLessEqual(elapsed, 10.0)


@tagged('-standard', '-at_install', 'post_install', 'dist_perf_study')
class TestSyncBatchShapeStudy(_BatchShapeCommon):
    """NFR-PER-05 / NFR-PER-01 study for the mobile Step 10 finding B-2 (not a gate): the day batch profiled, batch
    sizes timed without the profiler, both limits at once, and the full SDD-26 day split by the app's rule."""

    def test_measured_batch_shape(self):
        import cProfile
        import io
        import pstats
        profile = cProfile.Profile()
        self._shape(20, 150, 30, profile=profile)
        out = io.StringIO()
        stats = pstats.Stats(profile, stream=out).sort_stats('cumulative')
        stats.print_stats(45)
        stats.sort_stats('tottime').print_stats(30)
        stats.sort_stats('cumulative').print_stats(r'_compute|recompute|mail_thread|track|_message_log|_read_group', 40)
        stats.sort_stats('cumulative').print_callees(r'_dist_create_from_sync|_api_sync_item|_api_item_collection|'
                                                     r'_api_item_retailer|dist_pre_invoice.py:\d+\(create\)|sql_db.py:\d+\(_close\)')
        _logger.info('B-2 study profile:\n%s', out.getvalue())

    def test_timed_batch_sizes(self):
        for shape in ((20, 150, 30), (0, 150, 0), (0, 100, 0), (0, 50, 0), (0, 50, 30), (20, 50, 30), (20, 0, 30), (20, 0, 0), (20, 150, 30)):
            self._shape(*shape)

    def test_both_limits_at_once(self):
        """200 items and 1,000 sale lines together: 20 retailers, 67 sales, 113 collections."""
        self._send(self._bound_batch(collections=113), 'B-2 study, both limits')

    def test_full_day_split_by_the_app_rule(self):
        """NFR-PER-01's day (20 new retailers, 150 sales of 15 lines, 50 collections) in outbox order, split into
        batches of at most 200 items and 1,000 sale lines (DEC-117, FR-APP-SYNC-03): server time per batch and in
        total, and the request size of each batch (the network part is measured by the mobile conversation)."""
        import json
        type(self).shape_run += 1
        run = self.shape_run
        outbox, col = [], 0
        for i in range(150):                        # a retailer every 7–8 sales, a collection every 3 sales
            if i % 15 in (0, 7) and i // 15 * 2 + (i % 15 == 7) < 20:
                outbox.append(self._retailer_item(run, len([x for x in outbox if x['type'] == 'retailer'])))
            outbox.append(self._sale_item(run, i))
            if i % 3 == 2 and col < 50:
                outbox.append(self._collection_item(run, col, run, i))
                col += 1
        batches, batch, lines = [], [], 0
        for item in outbox:
            n = len(item.get('lines', ()))
            if batch and (len(batch) == 200 or lines + n > 1000):
                batches.append(batch)
                batch, lines = [], 0
            batch.append(item)
            lines += n
        batches.append(batch)
        total = 0.0
        for k, batch in enumerate(batches, 1):
            seconds, _queries = self._send(batch, 'NFR-PER-01 day, batch %s/%s (%s bytes)' % (
                k, len(batches), len(json.dumps({'items': batch}))))
            total += seconds
            self.assertLessEqual(seconds, 10.0)
        _logger.info('NFR-PER-01 day split by the app rule: %s items in %s batches, server %.2f s in total',
                     len(outbox), len(batches), total)

