import uuid

import psycopg2
from psycopg2 import errorcodes

from odoo import SUPERUSER_ID, api
from odoo.service.model import retrying
from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools import mute_logger

ADM = 'dist_van_sales.group_dist_admin'


@tagged('post_install', '-at_install', 'dist_concurrency')
class TestInitializeConcurrency(TransactionCase):
    """FR-SET-03 / SE-02 under concurrency (supervisor clarification D2): two real
    transactions press Initialize on the same configuration.

    Uses separate, committed cursors, so it runs only on disposable ``dvs_test_*`` databases and
    leaves its own company/warehouse there (the database is dropped by the runner).
    """

    def setUp(self):
        super().setUp()
        if not self.env.cr.dbname.startswith('dvs_test_'):
            self.skipTest('commits data: runs only on disposable dvs_test_* databases')
        tag = uuid.uuid4().hex[:6]
        with self.registry.cursor() as cr:
            env = api.Environment(cr, SUPERUSER_ID, {})
            self.company = env['res.company'].create({'name': 'Dist concurrency %s' % tag})
            self.wh = env['stock.warehouse'].create({'name': 'Conc %s' % tag, 'code': 'C' + tag[:4].upper(),
                                                     'company_id': self.company.id})
            self.adm = env['res.users'].create({
                'name': 'Conc ADM %s' % tag, 'login': 'conc_adm_%s' % tag,
                'company_id': self.company.id, 'company_ids': [(6, 0, self.company.ids)],
                'groups_id': [(6, 0, [env.ref(ADM).id])],
            })
            self.cfg_id = env['dist.warehouse.config'].create({'warehouse_id': self.wh.id}).id
            cr.commit()

    def _env(self, cr):
        return api.Environment(cr, self.adm.id, {'allowed_company_ids': [self.company.id]})

    def _counts(self, cr):
        cr.execute("""SELECT (SELECT count(*) FROM stock_location WHERE company_id = %(c)s),
                             (SELECT count(*) FROM stock_picking_type WHERE company_id = %(c)s),
                             (SELECT count(*) FROM stock_route WHERE company_id = %(c)s),
                             (SELECT count(*) FROM stock_rule WHERE company_id = %(c)s)""", {'c': self.company.id})
        return cr.fetchone()

    def test_concurrent_initialize(self):
        """Second press serializes on the row lock, fails with a serialization error on its stale
        snapshot, and the standard retry creates nothing: exactly one set of records exists."""
        cr_a = self.registry.cursor()
        cr_b = self.registry.cursor()
        cr_probe = self.registry.cursor()
        try:
            base = self._counts(cr_probe)
            cr_probe.rollback()
            env_b = self._env(cr_b)
            # B establishes its snapshot before A commits (REPEATABLE READ).
            self.assertFalse(env_b['dist.warehouse.config'].browse(self.cfg_id).vehicles_view_location_id)
            env_a = self._env(cr_a)
            env_a['dist.warehouse.config'].browse(self.cfg_id).action_initialize()
            env_a.flush_all()
            # While A holds the row lock, nobody else can take it.
            cr_probe.execute("SET LOCAL lock_timeout = '300ms'")
            with mute_logger('odoo.sql_db'), self.assertRaises(psycopg2.errors.LockNotAvailable):
                cr_probe.execute('SELECT id FROM dist_warehouse_config WHERE id = %s FOR UPDATE', [self.cfg_id])
            cr_probe.rollback()
            cr_a.commit()
            # B presses Initialize on its stale snapshot: the lock wait ends in a serialization failure.
            with mute_logger('odoo.sql_db'), self.assertRaises(psycopg2.errors.SerializationFailure) as cm:
                env_b['dist.warehouse.config'].browse(self.cfg_id).action_initialize()
            self.assertEqual(cm.exception.pgcode, errorcodes.SERIALIZATION_FAILURE)
            cr_b.rollback()
            env_b.invalidate_all()
            # The request layer's standard retry (odoo.service.model.retrying) re-runs on a fresh
            # snapshot and finds everything initialized.
            action = retrying(lambda: env_b['dist.warehouse.config'].browse(self.cfg_id).action_initialize(), env_b)
            self.assertIn('Nothing to create', action['params']['message'])
            after = self._counts(cr_probe)
            self.assertEqual(tuple(a - b for a, b in zip(after, base)), (2, 1, 1, 1))
        finally:
            for cr in (cr_a, cr_b, cr_probe):
                cr.rollback()
                cr.close()

    def test_retry_from_stale_snapshot(self):
        """Both presses go through the standard retry wrapper: one creates, one creates nothing."""
        cr_a = self.registry.cursor()
        cr_b = self.registry.cursor()
        try:
            env_b = self._env(cr_b)
            cr_b.execute('SELECT count(*) FROM stock_route WHERE company_id = %s', [self.company.id])
            routes_before = cr_b.fetchone()[0]  # also establishes B's snapshot
            env_b['dist.warehouse.config'].browse(self.cfg_id).read(['active'])
            env_a = self._env(cr_a)
            first = retrying(lambda: env_a['dist.warehouse.config'].browse(self.cfg_id).action_initialize(), env_a)
            with mute_logger('odoo.service.model', 'odoo.sql_db'):
                second = retrying(lambda: env_b['dist.warehouse.config'].browse(self.cfg_id).action_initialize(), env_b)
            self.assertIn('Initialization complete', first['params']['message'])
            self.assertIn('Nothing to create', second['params']['message'])
            cr_b.execute('SELECT count(*) FROM stock_route WHERE company_id = %s', [self.company.id])
            self.assertEqual(cr_b.fetchone()[0] - routes_before, 1)
        finally:
            for cr in (cr_a, cr_b):
                cr.rollback()
                cr.close()
