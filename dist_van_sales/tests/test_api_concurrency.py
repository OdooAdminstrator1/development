"""Step 7 API concurrency in committed transactions (DEC-113 P-07, P-13; NFR-REL-01): two connections run the same
``/sync`` service as the distributor; the stale one fails with 40001 on the versioned lock and Odoo's ``retrying``
re-runs it with a fresh snapshot. Disposable dvs_test_* databases only."""
import uuid

import psycopg2

from odoo.service.model import retrying
from odoo.tests import tagged
from odoo.tools import mute_logger

from .test_stock_lock_integration import TestStep4Concurrency


@tagged('post_install', '-at_install', 'dist_concurrency')
class TestApiConcurrency(TestStep4Concurrency):
    """NFR-REL-01 / INT-API-16 / D-08 / SM-02-T01 G3 through ``dist.api`` as the distributor's own user."""

    # the inherited Step 4 races are covered by TestStep4Concurrency itself
    test_cancel_then_stale_start_closing = test_start_closing_then_stale_cancel = None
    test_sale_against_start_closing = test_simultaneous_collections = None
    test_cancellation_then_stale_validation = test_validation_then_stale_cancellation = None

    def setUp(self):
        super().setUp()
        i = self.ids_
        with self.registry.cursor() as cr:
            env = self._env(cr)
            dist2 = env['dist.distributor'].browse(i['distributor2'])
            device = env['dist.device'].create({'distributor_id': dist2.id, 'device_uid': 'conc-%s' % uuid.uuid4().hex})
            device._dist_system().write({'state': 'approved'})
            # a third distributor of the region with van 3 and no distributor-day yet (P-13)
            adm = env['res.users'].browse(i['adm'])
            wiz = env['dist.distributor.account.wizard'].with_user(adm).create({
                'name': 'LI dist 3', 'login': 'li_d3_%s' % uuid.uuid4().hex[:6], 'password': 'Initial1',
                'region_id': dist2.region_id.id, 'phone': '0997'})
            dist3 = env['dist.distributor'].browse(wiz.action_create_account()['res_id'])
            dist3._dist_system().write({'account_state': 'active', 'password_changed': True})   # past the first-login gate
            env['dist.vehicle'].browse(i['van3'])._dist_system().write({'distributor_id': dist3.id})
            env['dist.assignment.history'].with_user(adm)._dist_record_assignment(
                dist3, 'vehicle', vehicle=env['dist.vehicle'].browse(i['van3']), handover_mode='zero_stock')
            self._incoming_env(env(su=True), i['van3'], 6)
            device3 = env['dist.device'].create({'distributor_id': dist3.id, 'device_uid': 'conc3-%s' % uuid.uuid4().hex})
            device3._dist_system().write({'state': 'approved'})
            i.update({'device2': device.id, 'distributor3': dist3.id, 'device3': device3.id})
            cr.commit()

    def _caller(self, env, distributor_key='distributor2', device_key='device2'):
        distributor = env['dist.distributor'].sudo().browse(self.ids_[distributor_key])
        user_env = env(user=distributor.user_id.id)
        return user_env, {'distributor': user_env['dist.distributor'].browse(distributor.id),
                          'device': user_env['dist.device'].browse(self.ids_[device_key]),
                          'user': user_env.user}

    def _sync_race(self, items_a, items_b, distributor_key='distributor2', device_key='device2', snapshot=None):
        """A commits first; B took its snapshot before; B's first run fails with 40001 and ``retrying`` re-runs it."""
        cr_a, cr_b = self.registry.cursor(), self.registry.cursor()
        try:
            env_b, caller_b = self._caller(self._env(cr_b), distributor_key, device_key)
            (snapshot or (lambda e: e['dist.business.day'].browse(self.ids_['bd']).state))(env_b)
            env_a, caller_a = self._caller(self._env(cr_a), distributor_key, device_key)
            result_a = env_a['dist.api']._api_sync(caller_a, items_a)['data']['results']
            cr_a.commit()
            with mute_logger('odoo.sql_db'), self.assertRaises(psycopg2.errors.SerializationFailure):
                env_b['dist.api']._api_sync(caller_b, items_b)
            cr_b.rollback()
            env_b.invalidate_all()
            with mute_logger('odoo.service.model', 'odoo.sql_db'):
                result_b = retrying(lambda: env_b['dist.api']._api_sync(caller_b, items_b), env_b)['data']['results']
            cr_b.commit()
            return result_a, result_b
        finally:
            self._close(cr_a, cr_b)

    def _sale_item(self, qty=1):
        return {'type': 'pre_invoice', 'client_uuid': 'race-%s' % uuid.uuid4().hex, 'business_day_id': self.ids_['bd'],
                'retailer_id': self.ids_['retailer'], 'date_sale': '2026-11-25T08:00:00Z', 'amount_paid_at_sale': 0.0,
                'lines': [{'product_id': self.ids_['product'], 'packaging_id': None, 'qty_entered': qty,
                           'price_unit_base': self.ids_['price']}]}

    def test_parallel_identical_sales_one_record(self):
        """NFR-REL-01 AC: two parallel identical batches create one record set; the second answers duplicate with
        the same server id; one sync-log row per committed answer."""
        item = self._sale_item()
        result_a, result_b = self._sync_race([item], [item])
        self.assertEqual((result_a[0]['status'], result_b[0]['status']), ('accepted', 'duplicate'))
        self.assertEqual(result_a[0]['server_id'], result_b[0]['server_id'])
        with self.registry.cursor() as cr:
            env = self._env(cr)
            self.assertEqual(env['dist.pre.invoice'].search_count([('client_uuid', '=', item['client_uuid'])]), 1)
            self.assertEqual(env['dist.sync.log'].search([('client_uuid', '=', item['client_uuid'])]).mapped('result'),
                             ['duplicate', 'accepted'])

    def test_parallel_identical_cancels_apply_once(self):
        """D-08 / DEC-113 P-07: the same cancellation sent twice in parallel is applied once (accepted + duplicate)
        and releases the van quantity once."""
        i = self.ids_
        with self.registry.cursor() as cr:
            env = self._env(cr)
            van = env['dist.vehicle'].browse(i['van2'])
            product = env['product.product'].browse(i['product'])
            before = van._dist_available_for_sale().get(product, 0.0)
            client_uuid = env['dist.pre.invoice'].browse(i['inv']).client_uuid
        cancel = {'type': 'pre_invoice_cancel', 'client_uuid': 'cxl-%s' % uuid.uuid4().hex,
                  'pre_invoice_client_uuid': client_uuid, 'reason_id': i['reason']}
        result_a, result_b = self._sync_race([cancel], [cancel])
        self.assertEqual((result_a[0]['status'], result_b[0]['status']), ('accepted', 'duplicate'))
        with self.registry.cursor() as cr:
            env = self._env(cr)
            invoice = env['dist.pre.invoice'].browse(i['inv'])
            self.assertEqual((invoice.state, invoice.cancel_client_uuid), ('cancelled', cancel['client_uuid']))
            after = env['dist.vehicle'].browse(i['van2'])._dist_available_for_sale().get(
                env['product.product'].browse(i['product']), 0.0)
            self.assertAlmostEqual(after - before, 4.0)                     # released once, not twice

    def test_concurrent_first_items_one_day(self):
        """SM-02-T01 G3 / SE-28 / DEC-113 P-13: two first sales of the same distributor on the same Business Day in
        parallel create one distributor-day, with its opening snapshot taken before the first sale."""
        first, second = self._sale_item(), self._sale_item()
        result_a, result_b = self._sync_race([first], [second], 'distributor3', 'device3')
        self.assertEqual((result_a[0]['status'], result_b[0]['status']), ('accepted', 'accepted'), (result_a, result_b))
        with self.registry.cursor() as cr:
            env = self._env(cr)
            days = env['dist.distributor.day'].search([('distributor_id', '=', self.ids_['distributor3']),
                                                       ('business_day_id', '=', self.ids_['bd'])])
            self.assertEqual(len(days), 1)
            self.assertEqual(days.line_ids.mapped('opening_qty'), [6.0])
            self.assertEqual(env['dist.pre.invoice'].search_count([('distributor_day_id', '=', days.id)]), 2)

    # ------------------------------------------------------------------ W-05 Merge against a sale (DEC-115 D-17)
    def _proposal(self):
        """distributor2 proposes a retailer from the app (office-and-app mode) and commits it."""
        with self.registry.cursor() as cr:
            env = self._env(cr)
            env['res.company'].browse(self.ids_['company']).dist_retailer_creation_mode = 'office_and_app'
            cr.commit()
            user_env, caller = self._caller(env)
            item = {'type': 'retailer', 'client_uuid': 'rp-%s' % uuid.uuid4().hex, 'name': 'Proposed', 'shop_name': 'Proposed',
                    'phone': '0955%06d' % (uuid.uuid4().int % 1000000)}
            result = user_env['dist.api']._api_sync(caller, [item])['data']['results'][0]
            self.assertEqual(result['status'], 'accepted', result)
            cr.commit()
            return result['server_id']

    def _merge(self, env, proposal):
        adm = env(user=self.ids_['adm'])
        adm['dist.retailer.reject.wizard'].create({'retailer_id': proposal, 'mode': 'merge',
                                                   'target_id': self.ids_['retailer']}).action_confirm()

    def _sale_to(self, proposal):
        item = self._sale_item()
        item.pop('retailer_id')
        item['retailer_id'] = proposal
        return item

    def _race(self, first, second):
        """A runs ``first`` and commits; B took its snapshot before, fails with 40001, and is retried by Odoo."""
        cr_a, cr_b = self.registry.cursor(), self.registry.cursor()
        try:
            env_b = self._env(cr_b)
            env_b['dist.business.day'].browse(self.ids_['bd']).state                  # B's snapshot
            first(self._env(cr_a))
            cr_a.commit()
            with mute_logger('odoo.sql_db'), self.assertRaises(psycopg2.errors.SerializationFailure):
                second(env_b)
            cr_b.rollback()
            env_b.invalidate_all()
            with mute_logger('odoo.service.model', 'odoo.sql_db'):
                result = retrying(lambda: second(env_b), env_b)
            cr_b.commit()
            return result
        finally:
            self._close(cr_a, cr_b)

    def test_sale_then_stale_merge_moves_it(self):
        """D-17: a sale to the proposed retailer commits after the merge's snapshot; the merge (van lock of the
        proposing distributor) fails with 40001, is retried, and moves that sale too."""
        proposal = self._proposal()
        sale = self._sale_to(proposal)

        def do_sale(env):
            user_env, caller = self._caller(env)
            self.assertEqual(user_env['dist.api']._api_sync(caller, [sale])['data']['results'][0]['status'], 'accepted')
        self._race(do_sale, lambda env: self._merge(env, proposal))
        with self.registry.cursor() as cr:
            env = self._env(cr)
            invoice = env['dist.pre.invoice'].search([('client_uuid', '=', sale['client_uuid'])])
            self.assertEqual(invoice.retailer_id.id, self.ids_['retailer'])
            self.assertFalse(env['dist.pre.invoice'].search_count([('retailer_id', '=', proposal)]))
            self.assertEqual(env['dist.retailer'].browse(proposal).merged_into_id.id, self.ids_['retailer'])

    def test_merge_then_stale_sale_refused(self):
        """D-17: the merge commits after the sale's snapshot; the sale fails with 40001, is retried, and is refused
        because the retailer is rejected; nothing is created on the merged retailer."""
        proposal = self._proposal()
        sale = self._sale_to(proposal)

        def do_sale(env):
            user_env, caller = self._caller(env)
            return user_env['dist.api']._api_sync(caller, [sale])['data']['results'][0]
        result = self._race(lambda env: self._merge(env, proposal), do_sale)
        self.assertEqual((result['status'], result['error_code']), ('rejected', 'RETAILER_NOT_ALLOWED'), result)
        with self.registry.cursor() as cr:
            self.assertFalse(self._env(cr)['dist.pre.invoice'].search_count([('retailer_id', '=', proposal)]))

