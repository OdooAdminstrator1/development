import uuid

import psycopg2

from odoo import SUPERUSER_ID, api
from odoo.exceptions import UserError
from odoo.service.model import retrying
from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools import mute_logger


@tagged('post_install', '-at_install', 'dist_concurrency', 'dist_van_lock')
class TestVanStockLock(TransactionCase):
    """Proof P-S2-1 (architecture §6 rev 3; review 13 item 3): versioned van stock lock with
    separate committed transactions and controlled interleavings. Commits its own company data:
    disposable dvs_test_* databases only (dropped by the runner)."""

    def setUp(self):
        super().setUp()
        if not self.env.cr.dbname.startswith('dvs_test_'):
            self.skipTest('commits data: runs only on disposable dvs_test_* databases')
        tag = uuid.uuid4().hex[:5]
        with self.registry.cursor() as cr:
            env = api.Environment(cr, SUPERUSER_ID, {})
            company = env['res.company'].create({'name': 'Van lock %s' % tag})
            env = env(context={'allowed_company_ids': company.ids})
            company.dist_pricelist_id = env['product.pricelist'].create({'name': 'PL %s' % tag, 'company_id': company.id})
            wh = env['stock.warehouse'].create({'name': 'VL %s' % tag, 'code': 'V' + tag[:4].upper(), 'company_id': company.id})
            cfg = env['dist.warehouse.config'].create({'warehouse_id': wh.id})
            cfg._dist_initialize_missing()  # superuser fixture (SE-02 body)
            product = env['product.product'].create({'name': 'VL prod %s' % tag, 'type': 'product',
                                                     'dist_sold_by_distributors': True, 'company_id': company.id})
            tpl = env['dist.load.template'].create({'name': 'VL tpl', 'company_id': company.id,
                                                    'line_ids': [(0, 0, {'product_id': product.id, 'quantity': 1})]})
            van = env['dist.vehicle'].create({'name': 'VL van', 'plate_number': 'VL-%s' % tag, 'home_warehouse_id': wh.id,
                                              'default_template_id': tpl.id, 'company_id': company.id})
            other = env['product.product'].create({'name': 'VL other %s' % tag, 'type': 'product', 'company_id': company.id})
            env['stock.quant']._update_available_quantity(product, van.location_id, 5)
            self.ids_ = {'company': company.id, 'van': van.id, 'product': product.id, 'loc': van.location_id.id,
                         'wh': wh.id, 'stock': wh.lot_stock_id.id, 'other': other.id, 'in_type': wh.in_type_id.id,
                         'supplier': env.ref('stock.stock_location_suppliers').id}
            cr.commit()

    # ------------------------------------------------------------------ helpers
    def _env(self, cr):
        return api.Environment(cr, SUPERUSER_ID, {'allowed_company_ids': [self.ids_['company']]})

    def _sql_qty(self, cr):
        cr.execute('SELECT COALESCE(SUM(quantity), 0) FROM stock_quant WHERE location_id = %s AND product_id = %s',
                   [self.ids_['loc'], self.ids_['product']])
        return cr.fetchone()[0]

    def _take(self, env, qty):
        """A stock-sensitive operation: lock the van, read van stock, refuse if insufficient,
        otherwise consume (stands in for a sale/transfer of Step 3)."""
        van = env['dist.vehicle'].browse(self.ids_['van'])
        van._dist_lock_van()
        product = env['product.product'].browse(self.ids_['product'])
        available = van._dist_van_quantities().get(product, 0.0)
        if available < qty:
            raise UserError('INSUFFICIENT_VAN_STOCK (%s < %s)' % (available, qty))
        env['stock.quant']._update_available_quantity(product, van.location_id, -qty)
        env.flush_all()
        return available

    def _cursors(self, n=2):
        return [self.registry.cursor() for _ in range(n)]

    def _close(self, *crs):
        for cr in crs:
            cr.rollback()
            cr.close()

    # ------------------------------------------------------------------ proofs
    def test_plain_row_lock_reads_stale_stock(self):
        """Negative control: a row lock on an unchanged vehicle row does NOT refresh the snapshot;
        the waiter sees stock that another transaction already consumed."""
        cr_a, cr_b, cr_c = self._cursors(3)
        try:
            self.assertEqual(self._sql_qty(cr_b), 5)                       # B's snapshot
            cr_a.execute('SELECT id FROM dist_vehicle WHERE id = %s FOR UPDATE', [self.ids_['van']])
            env_a = self._env(cr_a)
            env_a['stock.quant']._update_available_quantity(env_a['product.product'].browse(self.ids_['product']),
                                                            env_a['stock.location'].browse(self.ids_['loc']), -5)
            env_a.flush_all()
            cr_a.commit()
            cr_b.execute('SELECT id FROM dist_vehicle WHERE id = %s FOR UPDATE', [self.ids_['van']])  # no error
            self.assertEqual(self._sql_qty(cr_b), 5, 'stale: B still sees the consumed units')
            self.assertEqual(self._sql_qty(cr_c), 0, 'fresh state')
        finally:
            self._close(cr_a, cr_b, cr_c)

    def test_versioned_lock_forces_fresh_retry(self):
        """With the lock revision, the stale transaction fails with 40001; the standard request
        retry re-runs it on a fresh snapshot and sees the real stock."""
        cr_a, cr_b = self._cursors()
        try:
            env_b = self._env(cr_b)
            self.assertEqual(self._sql_qty(cr_b), 5)                       # B's snapshot
            env_a = self._env(cr_a)
            self._take(env_a, 5)
            cr_a.commit()
            with mute_logger('odoo.sql_db'), self.assertRaises(psycopg2.errors.SerializationFailure) as cm:
                env_b['dist.vehicle'].browse(self.ids_['van'])._dist_lock_van()
            self.assertEqual(cm.exception.pgcode, '40001')
            cr_b.rollback()
            env_b.invalidate_all()
            with mute_logger('odoo.service.model', 'odoo.sql_db'):
                with self.assertRaises(UserError) as cm2:
                    retrying(lambda: self._take(env_b, 5), env_b)
            self.assertIn('INSUFFICIENT_VAN_STOCK (0', str(cm2.exception))
        finally:
            self._close(cr_a, cr_b)

    def test_concurrent_holder_blocks_then_retry_no_oversell(self):
        """Two sales of the last 5 units: while A holds the lock B cannot take it; after A commits,
        B (stale) is retried and refused; stock never goes negative."""
        cr_a, cr_b, cr_c = self._cursors(3)
        try:
            env_b = self._env(cr_b)
            self.assertEqual(self._sql_qty(cr_b), 5)
            env_a = self._env(cr_a)
            self._take(env_a, 5)                                           # A holds the lock, uncommitted
            cr_c.execute("SET LOCAL lock_timeout = '300ms'")
            with mute_logger('odoo.sql_db'), self.assertRaises(psycopg2.errors.LockNotAvailable):
                cr_c.execute('SELECT id FROM dist_vehicle WHERE id = %s FOR UPDATE', [self.ids_['van']])
            cr_c.rollback()
            cr_a.commit()
            with mute_logger('odoo.service.model', 'odoo.sql_db'), self.assertRaises(UserError):
                retrying(lambda: self._take(env_b, 5), env_b)
            self.assertEqual(self._sql_qty(cr_c), 0, 'sold once, never oversold')
        finally:
            self._close(cr_a, cr_b, cr_c)

    def test_successful_retry_commits_once(self):
        """A stale but satisfiable operation is retried and succeeds exactly once."""
        cr_a, cr_b, cr_c = self._cursors(3)
        try:
            env_b = self._env(cr_b)
            self.assertEqual(self._sql_qty(cr_b), 5)
            self._take(self._env(cr_a), 2)
            cr_a.commit()
            with mute_logger('odoo.service.model', 'odoo.sql_db'):
                seen = retrying(lambda: self._take(env_b, 3), env_b)      # retrying commits on success
            self.assertEqual(seen, 3, 'retried with the fresh quantity (5 - 2)')
            self.assertEqual(self._sql_qty(cr_c), 0)
        finally:
            self._close(cr_a, cr_b, cr_c)

    def test_lock_does_not_change_write_date(self):
        """The lock revision does not touch write_date (incremental sync stays quiet)."""
        cr_a, = self._cursors(1)
        try:
            cr_a.execute('SELECT write_date, dist_lock_seq FROM dist_vehicle WHERE id = %s', [self.ids_['van']])
            before = cr_a.fetchone()
            self._env(cr_a)['dist.vehicle'].browse(self.ids_['van'])._dist_lock_van()
            cr_a.execute('SELECT write_date, dist_lock_seq FROM dist_vehicle WHERE id = %s', [self.ids_['van']])
            after = cr_a.fetchone()
            self.assertEqual(after[0], before[0])
            self.assertEqual(after[1], before[1] + 1)
        finally:
            self._close(cr_a)

    def test_ordinary_stock_operations_unaffected(self):
        """While a van is locked by another transaction, ordinary Odoo stock operations (a receipt
        into the warehouse stock, a quant update elsewhere) complete normally. Standard operations
        on the van location itself are not serialized by the lock until the Step-3 guards take it at
        entry (documented gate item)."""
        cr_a, cr_b = self._cursors()
        try:
            self._env(cr_a)['dist.vehicle'].browse(self.ids_['van'])._dist_lock_van()  # held, uncommitted
            env_b = self._env(cr_b)
            cr_b.execute("SET LOCAL lock_timeout = '2s'")
            other = env_b['product.product'].browse(self.ids_['other'])
            picking = env_b['stock.picking'].create({
                'picking_type_id': self.ids_['in_type'], 'location_id': self.ids_['supplier'],
                'location_dest_id': self.ids_['stock'],
                'move_ids': [(0, 0, {'name': 'in', 'product_id': other.id, 'product_uom_qty': 3,
                                     'product_uom': other.uom_id.id, 'location_id': self.ids_['supplier'],
                                     'location_dest_id': self.ids_['stock']})]})
            picking.action_confirm()
            picking.move_ids.quantity = 3
            picking.move_ids.picked = True
            picking.button_validate()
            self.assertEqual(picking.state, 'done')
            env_b['stock.quant']._update_available_quantity(env_b['product.product'].browse(self.ids_['product']),
                                                            env_b['stock.location'].browse(self.ids_['loc']), 1)
            env_b.flush_all()   # not blocked: the van lock is a module convention, taken by module guards
        finally:
            self._close(cr_a, cr_b)
