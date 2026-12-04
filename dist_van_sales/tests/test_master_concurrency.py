import uuid

import psycopg2

from odoo import SUPERUSER_ID, api
from odoo.service.model import retrying
from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools import mute_logger


@tagged('post_install', '-at_install', 'dist_concurrency')
class TestRegionChangeConcurrency(TransactionCase):
    """DEC-103 / SE-05: two transactions change the region of the same distributor; the second
    serializes on the locked, written distributor row (40001), is retried by the standard request
    retry and ends with exactly one open region history entry. Commits data: disposable dvs_test_*
    databases only (left for the runner to drop)."""

    def setUp(self):
        super().setUp()
        if not self.env.cr.dbname.startswith('dvs_test_'):
            self.skipTest('commits data: runs only on disposable dvs_test_* databases')
        tag = uuid.uuid4().hex[:6]
        with self.registry.cursor() as cr:
            env = api.Environment(cr, SUPERUSER_ID, {})
            company = env['res.company'].create({'name': 'Dist region conc %s' % tag})
            pl = env['product.pricelist'].create({'name': 'PL %s' % tag, 'company_id': company.id})
            company.dist_pricelist_id = pl
            adm = env['res.users'].create({
                # the creating user needs an email address: standard Odoo posts a notice on user creation
                'name': 'Conc ADM %s' % tag, 'login': 'conc_radm_%s' % tag, 'email': 'conc_%s@example.com' % tag,
                'company_id': company.id,
                'company_ids': [(6, 0, company.ids)],
                'groups_id': [(6, 0, [env.ref('dist_van_sales.group_dist_admin').id, env.ref('base.group_erp_manager').id,
                                      env.ref('base.group_partner_manager').id])]})
            Region = env['dist.region'].with_company(company)
            r1 = Region.create({'name': 'A', 'code': 'A', 'company_id': company.id})
            r2 = Region.create({'name': 'B', 'code': 'B', 'company_id': company.id})
            r3 = Region.create({'name': 'C', 'code': 'C', 'company_id': company.id})
            wiz = env['dist.distributor.account.wizard'].with_user(adm).with_company(company).create({
                'name': 'Conc dist', 'login': 'conc_dst_%s' % tag, 'password': 'Initial1', 'region_id': r1.id})
            dist_id = wiz.action_create_account()['res_id']
            cr.commit()
        self.ids_ = {'adm': adm.id, 'company': company.id, 'dist': dist_id, 'r2': r2.id, 'r3': r3.id}

    def _env(self, cr):
        return api.Environment(cr, self.ids_['adm'], {'allowed_company_ids': [self.ids_['company']]})

    def test_competing_region_changes(self):
        cr_a, cr_b = self.registry.cursor(), self.registry.cursor()
        try:
            env_b = self._env(cr_b)
            env_b['dist.distributor'].browse(self.ids_['dist']).read(['region_id'])  # B's snapshot
            env_a = self._env(cr_a)
            env_a['dist.distributor'].browse(self.ids_['dist']).region_id = self.ids_['r2']
            env_a.flush_all()
            cr_a.commit()
            with mute_logger('odoo.sql_db'), self.assertRaises(psycopg2.errors.SerializationFailure):
                env_b['dist.distributor'].browse(self.ids_['dist']).region_id = self.ids_['r3']
                env_b.flush_all()
            cr_b.rollback()
            env_b.invalidate_all()
            with mute_logger('odoo.service.model', 'odoo.sql_db'):
                retrying(lambda: env_b['dist.distributor'].browse(self.ids_['dist']).write({'region_id': self.ids_['r3']}), env_b)
            cr_b.execute("SELECT region_id, date_to IS NULL FROM dist_assignment_history "
                         "WHERE distributor_id = %s AND assignment_type = 'region' ORDER BY id", [self.ids_['dist']])
            rows = cr_b.fetchall()
            self.assertEqual(len(rows), 3)
            self.assertEqual([r[1] for r in rows], [False, False, True], 'exactly one open entry')
            self.assertEqual(rows[-1][0], self.ids_['r3'])
        finally:
            for cr in (cr_a, cr_b):
                cr.rollback()
                cr.close()
