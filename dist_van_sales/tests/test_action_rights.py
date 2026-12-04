"""FR-SEC-02 / NFR-SEC-06 (DEC-093): every action of SRS §8.5 that is built raises ``AccessError`` for each role
outside its listed groups, called directly on the model as an RPC call would. Rows that are not built yet are listed
in ``LATER`` and checked to be absent."""
from odoo.exceptions import AccessError
from odoo.tests import tagged

from .test_step4 import Step4Common
from .test_step6 import Step6Common

# §8.5 rows: (label, allowed roles, callable(test, env) -> None). Role codes: ADM SUP WHK CSH ACC AUD DST.
ROLES = ('ADM', 'SUP', 'WHK', 'CSH', 'ACC', 'AUD', 'DST')

# §8.5 rows that have no method yet (W-06 corrections wait for Q-S6-09/10/11 and a closed Business Day).
LATER = {}   # every §8.5 row is built (W-06 since DEC-115)


def _bd(t, env):
    return env['dist.business.day'].browse(t.bd.id)


def _day(t, env):
    return env['dist.distributor.day'].browse(t.day.id)


MODULE_ACTIONS = [
    ('dist.business.day.action_open_today', {'ADM', 'SUP'}, lambda t, env: _bd(t, env).action_open_today()),
    ('dist.business.day.action_close', {'ADM', 'SUP'}, lambda t, env: _bd(t, env).action_close()),
    ('dist.business.day.action_create_day_so', {'ADM', 'SUP'}, lambda t, env: _bd(t, env).action_create_day_so()),
    ('dist.distributor.day.action_topup', {'ADM', 'WHK'}, lambda t, env: _day(t, env).action_topup()),
    ('dist.vehicle.action_topup', {'ADM', 'WHK'}, lambda t, env: env['dist.vehicle'].browse(t.v1.id).action_topup()),
    ('dist.distributor.day.action_start_closing', {'ADM', 'SUP', 'WHK'}, lambda t, env: _day(t, env).action_start_closing()),
    ('dist.distributor.day.action_count_van', {'ADM', 'WHK'}, lambda t, env: _day(t, env).action_count_van()),
    ('dist.distributor.day.action_return_to_wh', {'ADM', 'WHK'}, lambda t, env: _day(t, env).action_return_to_wh()),
    ('dist.distributor.day.action_report_damaged', {'ADM', 'SUP', 'WHK'}, lambda t, env: _day(t, env).action_report_damaged()),
    ('dist.distributor.day.action_stock_done', {'ADM', 'WHK'}, lambda t, env: _day(t, env).action_stock_done()),
    ('dist.distributor.day.action_reopen_stock', {'ADM', 'WHK'}, lambda t, env: _day(t, env).action_reopen_stock()),
    ('dist.distributor.day.action_register_handover', {'CSH', 'ACC'}, lambda t, env: _day(t, env).action_register_handover()),
    ('dist.distributor.day.action_register_collections', {'CSH', 'ACC'}, lambda t, env: _day(t, env).action_register_collections()),
    ('dist.distributor.day.action_approve_cash', {'ADM', 'SUP'}, lambda t, env: _day(t, env).action_approve_cash()),
    ('dist.distributor.day.action_discard', {'ADM', 'SUP'}, lambda t, env: _day(t, env).action_discard()),
    ('dist.pre.invoice cancel (W-04)', {'ADM', 'SUP'}, lambda t, env: env['dist.pre.invoice'].browse(t.inv.id).action_open_cancel()),
    ('dist.collection cancel (W-08)', {'ADM', 'SUP'}, lambda t, env: env['dist.collection'].browse(t.col.id).action_open_cancel()),
    ('dist.retailer.action_approve (W-05)', {'ADM', 'SUP'}, lambda t, env: env['dist.retailer'].browse(t.rt_ta.id).action_approve()),
    ('dist.retailer.action_reject (W-05)', {'ADM', 'SUP'}, lambda t, env: env['dist.retailer'].browse(t.rt_ta.id).action_reject()),
    ('dist.vehicle reassign (W-02)', {'ADM'}, lambda t, env: env['dist.vehicle'].browse(t.v1.id).action_open_reassign()),
    ('dist.distributor create account (W-07)', {'ADM'},
     lambda t, env: env['dist.distributor.account.wizard'].new({'mode': 'create', 'name': 'X', 'login': 'x_fr_sec_02'}).action_create_account()),
    ('dist.distributor.action_deactivate (W-07)', {'ADM'}, lambda t, env: env['dist.distributor'].browse(t.d2.id).action_deactivate()),
    ('dist.distributor.action_reactivate (W-07)', {'ADM'}, lambda t, env: env['dist.distributor'].browse(t.d2.id).action_reactivate()),
    ('dist.device.action_approve', {'ADM'}, lambda t, env: env['dist.device'].browse(t.dev_c.id).action_approve()),
    ('dist.device block', {'ADM'}, lambda t, env: env['dist.device'].browse(t.dev_c.id).action_open_block()),
    ('dist.device.action_unblock', {'ADM'}, lambda t, env: env['dist.device'].browse(t.dev_c.id).action_unblock()),
    ('stock.scrap.action_validate (vehicle source)', {'ADM', 'SUP'}, lambda t, env: env['stock.scrap'].browse(t.scrap.id).action_validate()),
    ('stock.picking.button_validate (distribution kind)', {'ADM', 'WHK'},
     lambda t, env: env['stock.picking'].browse(t.sold.id).button_validate()),
]


class _RightsMixin:

    def _role_users(self):
        return {'ADM': self.adm, 'SUP': self.sup, 'WHK': self.whk, 'CSH': self.csh, 'ACC': self.acc, 'AUD': self.aud,
                'DST': self.dst}

    def _assert_refused(self, rows):
        users = self._role_users()
        for label, allowed, call in rows:
            for role in ROLES:
                if role in allowed:
                    continue
                user = users[role]
                with self.subTest(action=label, role=role), self.env.cr.savepoint():
                    with self.assertRaises(AccessError, msg='%s by %s' % (label, role)):
                        call(self, self.env(user=user))


@tagged('post_install', '-at_install')
class TestActionRights(_RightsMixin, Step4Common):

    def test_section_8_5_refusals(self):
        """FR-SEC-02 AC: RPC call of action_close by a Keeper → AccessError; and every other built §8.5 action for
        every role outside its row."""
        self.inv = self._sale(2)
        self.col = self._collect(self.inv, 1.0)
        self.scrap = self.env['stock.scrap'].with_user(self.whk).create({
            'product_id': self.prod_a.id, 'scrap_qty': 1, 'location_id': self.v1.location_id.id,
            'dist_scrap_reason_ids': [(6, 0, self.reason.ids)]})
        self.day.with_user(self.whk).action_start_closing()
        self.sold = self.day._dist_sold_picking()
        self.assertTrue(self.sold)
        self._assert_refused(MODULE_ACTIONS)

    def test_later_rows_absent(self):
        """§8.5 rows that wait for a decision have no method yet (nothing reachable by RPC)."""
        for (model, method), why in LATER.items():
            self.assertFalse(hasattr(self.env[model], method), why)

    def test_record_correction_refusals(self):
        """§8.5 action_record_correction (DEC-115): ADM, SUP, WHK, ACC only; every other role is refused."""
        self._assert_refused([('action_record_correction', {'ADM', 'SUP', 'WHK', 'ACC'},
                               lambda t, env: _bd(t, env).action_record_correction())])


@tagged('post_install', '-at_install')
class TestActionRightsDaySo(_RightsMixin, Step6Common):

    def test_day_so_refusals(self):
        """§8.5 sale.order.action_confirm (ADM, SUP, ACC) and action_cancel (ADM, SUP) on a Day SO."""
        self._sale(1)
        self._clear()
        self._create_day_so()
        self.order = self.day.sale_order_id
        self.assertTrue(self.order.dist_is_day_so)
        self._assert_refused([
            ('sale.order.action_confirm (Day SO)', {'ADM', 'SUP', 'ACC'},
             lambda t, env: env['sale.order'].browse(t.order.id).action_confirm()),
            ('sale.order.action_cancel (Day SO)', {'ADM', 'SUP'},
             lambda t, env: env['sale.order'].browse(t.order.id).action_cancel()),
        ])
