from datetime import date, datetime, timedelta
from unittest.mock import patch

from freezegun import freeze_time

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from .common import DistOpsCommon


@tagged('post_install', '-at_install')
class TestBusinessDay(DistOpsCommon):
    """M-12, SM-01-T01, FR-BD-01/02/03/05, BR-07, BR-10, SDD-03, SDD-24, FR-SET-04 (Q-S3-12)."""

    def test_open_today(self):
        """FR-BD-01 / BR-10: SUP opens today's BD; no date input; one per company per date."""
        bd = self.bd
        self.assertEqual((bd.state, bd.opened_by_id, bd.company_id), ('open', self.sup, self.c1))
        self.assertEqual(bd.name, 'BD-%s' % bd.date.isoformat())
        self.assertEqual(bd.date, self.env['dist.business.day'].with_user(self.sup)._dist_today(self.c1))
        with self.assertRaises(UserError) as cm:  # FR-BD-03
            self._open_bd(self.adm)
        self.assertIn(bd.name, str(cm.exception))

    def test_open_rights(self):
        for user in (self.whk, self.csh, self.acc, self.aud, self.sales):
            with self.assertRaises(AccessError, msg=user.login):
                self.env['dist.business.day'].with_user(user).action_open_today()
        with self.assertRaises(UserError):
            self.env['dist.business.day'].with_user(self.adm).create({'date': '2026-01-01', 'company_id': self.c1.id})

    def test_open_requires_settings(self):
        """SM-01-T01 G3 = FR-SET-04 (Q-S3-12): pricelist, Distribution Customer and tax."""
        company = self.env['res.company'].create({'name': 'BD settings co'})
        user = new_test_user(self.env, login='dist_bd_sup2', groups='dist_van_sales.group_dist_supervisor',
                             company_id=company.id, company_ids=[(6, 0, company.ids)])
        with self.assertRaises(UserError) as cm:
            self.env['dist.business.day'].with_user(user).with_company(company).action_open_today()
        for label in ('Distribution pricelist', 'Distribution Customer', 'Distribution sales tax'):
            self.assertIn(label, str(cm.exception))
        self.assertFalse(self.env['dist.business.day'].search([('company_id', '=', company.id)]))

    def test_public_holiday(self):
        """INT-ODOO-07 / FR-BD-02 / BR-07 / SDD-24 / ASM-04: a company-wide leave intersecting today refuses opening; a leave of
        another company does not; partial-day leaves count (Q-S3-09 default)."""
        company = self.c2
        company.write({'dist_pricelist_id': self.pl2.id, 'dist_customer_id': self.customer.id})
        company.dist_sales_tax_id = self._make_tax(company)
        user = new_test_user(self.env, login='dist_hol_sup', groups='dist_van_sales.group_dist_supervisor',
                             company_id=company.id, company_ids=[(6, 0, company.ids)], tz='UTC')
        BD = self.env['dist.business.day'].with_user(user).with_company(company)
        today = BD._dist_today(company)
        noon = datetime.combine(today, datetime.min.time()) + timedelta(hours=10)
        other = self.env['resource.calendar.leaves'].with_company(self.c1).create({
            'name': 'Other company', 'calendar_id': self.c1.resource_calendar_id.id,
            'date_from': noon, 'date_to': noon + timedelta(hours=2)})
        self.assertEqual(other.company_id, self.c1)
        self.assertFalse(BD._dist_public_holiday(company, today))
        leave = self.env['resource.calendar.leaves'].with_company(company).create({'name': 'National day',
                                                             'calendar_id': False, 'date_from': noon,
                                                             'date_to': noon + timedelta(hours=2)})
        self.assertTrue(BD._dist_public_holiday(company, today))
        self.assertFalse(BD._dist_public_holiday(company, today + timedelta(days=1)))
        with self.assertRaises(UserError) as cm:
            BD.action_open_today()
        self.assertIn('public holiday', str(cm.exception))
        leave.unlink()
        bd = self.env['dist.business.day'].browse(BD.action_open_today()['res_id'])
        self.assertEqual((bd.company_id, bd.date), (company, today))

    def test_today_uses_user_timezone(self):
        """SDD-03 / Q-S3-09: today = opening user's timezone date (fallback company calendar tz, UTC)."""
        BD = self.env['dist.business.day']
        far_east = new_test_user(self.env, login='dist_tz_e', groups='dist_van_sales.group_dist_supervisor', tz='Pacific/Kiritimati')
        far_west = new_test_user(self.env, login='dist_tz_w', groups='dist_van_sales.group_dist_supervisor', tz='Pacific/Pago_Pago')
        no_tz = new_test_user(self.env, login='dist_tz_n', groups='dist_van_sales.group_dist_supervisor', tz=False)
        self.c1.resource_calendar_id.tz = 'Asia/Riyadh'
        # frozen clock (UTC) on both sides of each local midnight: Kiritimati (UTC+14) turns 11 March at 10:00 UTC,
        # Pago Pago (UTC-11) at 11:00 UTC, Riyadh (UTC+3) at 21:00 UTC the day before; neither zone has DST
        cases = [
            ('2026-03-10 09:59:59', date(2026, 3, 10), date(2026, 3, 9), date(2026, 3, 10)),
            ('2026-03-10 10:00:00', date(2026, 3, 11), date(2026, 3, 9), date(2026, 3, 10)),   # 2 days apart
            ('2026-03-10 10:59:59', date(2026, 3, 11), date(2026, 3, 9), date(2026, 3, 10)),   # 2 days apart
            ('2026-03-10 11:00:00', date(2026, 3, 11), date(2026, 3, 10), date(2026, 3, 10)),
            ('2026-03-10 20:59:59', date(2026, 3, 11), date(2026, 3, 10), date(2026, 3, 10)),
            ('2026-03-10 21:00:00', date(2026, 3, 11), date(2026, 3, 10), date(2026, 3, 11)),
        ]
        for moment, east, west, company in cases:
            with self.subTest(moment=moment), freeze_time(moment):
                self.assertEqual(BD.with_user(far_east)._dist_today(self.c1), east)
                self.assertEqual(BD.with_user(far_west)._dist_today(self.c1), west)
                self.assertEqual(BD.with_user(no_tz)._dist_today(self.c1), company, 'fallback: company calendar tz')
        self.c1.resource_calendar_id = False
        with freeze_time('2026-03-10 23:59:59'):
            self.assertEqual(BD.with_user(no_tz)._dist_today(self.c1), date(2026, 3, 10), 'fallback: UTC')
        with freeze_time('2026-03-11 00:00:00'):
            self.assertEqual(BD.with_user(no_tz)._dist_today(self.c1), date(2026, 3, 11), 'fallback: UTC')

    def test_close_not_available(self):
        """SM-01-T02 shipped off (release gate, set explicitly so the enabled candidate runs the same proof)."""
        from odoo.addons.dist_van_sales.models import day_so_service
        with patch.object(day_so_service, 'DIST_BD_CLOSE_ENABLED', False), self.assertRaisesRegex(UserError, 'not enabled yet'):
            self.bd.with_user(self.adm).action_close()
        self.assertEqual(self.bd.state, 'open')
        with self.assertRaises(AccessError):
            self.bd.with_user(self.whk).action_close()

    def test_closed_is_read_only(self):
        """FR-BD-05: closed BD and its distributor-days are read-only (fixture closes via the system)."""
        picking, _wiz = self._topup(self.whk)
        day = picking.dist_distributor_day_id
        self.bd._dist_system().write({'state': 'closed'})  # FIXTURE-ONLY (close not available)
        with self.assertRaises(UserError):
            self.bd.with_user(self.adm).write({'name': 'x'})
        with self.assertRaises(UserError):
            day.with_user(self.adm).write({'state': 'open'})
        with self.assertRaises(UserError):
            self.bd.with_user(self.adm).unlink()


@tagged('post_install', '-at_install')
class TestDistributorDayAndTopup(DistOpsCommon):
    """M-13, M-14, SM-02-T01/T11, FR-DDY-01/02/03, W-01, FR-LD-01…05, BR-06, BR-16, SET-W-05, DEC-102."""

    def test_topup_creates_day_and_draft_load(self):
        """X-07 / FR-LD-02 / FR-LD-03/05, FR-DDY-01/02, OOS-10 (home warehouse only): day created with snapshots and opening qty; one draft
        internal transfer home stock → van with template − available quantities."""
        picking, _wiz = self._topup(self.whk)
        day = picking.dist_distributor_day_id
        self.assertEqual((day.state, day.distributor_id, day.vehicle_id, day.warehouse_id, day.vehicle_location_id),
                         ('open', self.d1, self.v1, self.wh1, self.v1.location_id))
        self.assertEqual(day.name, '%s/%s' % (self.bd.name, self.d1.code))
        self.assertEqual({(l.product_id, l.opening_qty) for l in day.line_ids}, {(self.prod_a, 4.0)})
        self.assertEqual((picking.state, picking.dist_transfer_kind, picking.location_id, picking.location_dest_id,
                          picking.picking_type_id, picking.dist_business_day_id),
                         ('draft', 'load', self.wh1.lot_stock_id, self.v1.location_id, self.wh1.int_type_id, self.bd))
        self.assertEqual({(m.product_id, m.product_uom_qty) for m in picking.move_ids},
                         {(self.prod_a, 6.0), (self.prod_b, 48.0)})  # template 10 − 4; 48 − 0

    def test_second_topup_reuses_day_and_replay_refused(self):
        """FR-LD-04."""
        p1, wiz = self._topup(self.whk)
        with self.assertRaises(UserError):
            wiz.action_confirm()
        p2, _wiz2 = self._topup(self.adm, quantities=[(self.prod_a, 1)])
        self.assertEqual(p1.dist_distributor_day_id, p2.dist_distributor_day_id)
        self.assertEqual(self.env['dist.distributor.day'].search_count([('business_day_id', '=', self.bd.id)]), 1)

    def test_topup_rights_and_scope(self):
        """L-ACT-05 / RR-04b: WHK/ADM only; WHK of WH1 cannot top up a WH2 vehicle."""
        for user in (self.sup, self.csh, self.acc, self.aud):
            with self.assertRaises(AccessError, msg=user.login):
                self._topup(user)
        with self.assertRaises(AccessError):
            self._topup(self.whk, vehicle=self.v2)

    def test_topup_refusals(self):
        """SET-W-05 / DEC-102 / BR-06 / SM-02-T01 G2."""
        self.cfg1.active = False
        with self.assertRaises(UserError) as cm:
            self._topup(self.whk)
        self.assertIn('archived', str(cm.exception))
        self.cfg1.active = True
        self.cfg1.delivery_picking_type_id.sudo().default_location_src_id = self.wh1.lot_stock_id
        with self.assertRaises(UserError):
            self._topup(self.whk)
        self.cfg1.delivery_picking_type_id.sudo().default_location_src_id = self.cfg1.delivery_location_id
        self.d1.sudo()._dist_system().write({'account_state': 'deactivated'})
        with self.assertRaises(UserError):
            self._topup(self.whk)

    def test_topup_on_closed_bd_refused(self):
        self.bd._dist_system().write({'state': 'closed'})  # FIXTURE-ONLY
        with self.assertRaises(UserError):
            self._topup(self.whk)

    def test_manual_create(self):
        """FR-DDY-01 manual creation: only BD and distributor are accepted; duplicate refused."""
        Day = self.env['dist.distributor.day'].with_user(self.sup)
        with self.assertRaises(UserError):
            Day.create({'business_day_id': self.bd.id, 'distributor_id': self.d1.id, 'state': 'posted'})
        day = Day.create({'business_day_id': self.bd.id, 'distributor_id': self.d1.id})
        self.assertEqual(day.vehicle_id, self.v1)
        with self.assertRaises(UserError):
            Day.create({'business_day_id': self.bd.id, 'distributor_id': self.d1.id})
        with self.assertRaises(AccessError):
            self.env['dist.distributor.day'].with_user(self.whk).create({'business_day_id': self.bd.id, 'distributor_id': self.d2.id})

    def test_discard(self):
        """SM-02-T11 / FR-DDY-03: SUP/ADM discard an empty Open day; a day with a transfer is kept."""
        day = self.env['dist.distributor.day'].with_user(self.sup).create({'business_day_id': self.bd.id, 'distributor_id': self.d1.id})
        with self.assertRaises(AccessError):
            day.with_user(self.whk).action_discard()
        day.with_user(self.sup).action_discard()
        self.assertFalse(day.exists())
        picking, _wiz = self._topup(self.whk)
        with self.assertRaises(UserError):
            picking.dist_distributor_day_id.with_user(self.sup).action_discard()
        with self.assertRaises(UserError):
            picking.dist_distributor_day_id.with_user(self.adm).unlink()

    def test_day_scope(self):
        """RR-04a / RR-02b / RR-05r: WHK/SUP of WH1 see WH1 days; DST its own; AUD all."""
        p1, _w = self._topup(self.whk)
        day2 = self.env['dist.distributor.day'].with_user(self.adm).create({'business_day_id': self.bd.id, 'distributor_id': self.d2.id})
        day1 = p1.dist_distributor_day_id
        for user in (self.whk, self.sup):
            self.assertEqual(self.env['dist.distributor.day'].with_user(user).search([]), day1, user.login)
        self.assertEqual(self.env['dist.distributor.day'].with_user(self.d1.user_id).search([]), day1)
        self.assertEqual(self.env['dist.distributor.day'].with_user(self.aud).search([]), day1 | day2)
        with self.assertRaises(AccessError):
            day1.with_user(self.aud).write({'message_main_attachment_id': False})

    def test_unavailable_actions(self):
        p1, _w = self._topup(self.whk)
        day = p1.dist_distributor_day_id
        for method in ('action_start_closing', 'action_stock_done'):
            with self.assertRaises(UserError, msg=method):
                getattr(day.with_user(self.adm), method)()


@tagged('post_install', '-at_install')
class TestStockGuards(DistOpsCommon):
    """FR-SEC-04, SDD-25, FR-STK-06, FR-STK-07 (DEC-106), X-06/X-10 protection, FR-SET-05."""

    def _validate(self, picking, user):
        p = picking.with_user(user)
        p.action_confirm()
        for move in p.move_ids:
            move.quantity = move.product_uom_qty
        p.move_ids.picked = True
        return p.button_validate()

    def test_load_validation_rights(self):
        """FR-LD-06 / FR-SEC-04: a load transfer is validated by WHK; SUP is refused (TS-09)."""
        self.env['stock.quant']._update_available_quantity(self.prod_a, self.wh1.lot_stock_id, 100)
        self.env['stock.quant']._update_available_quantity(self.prod_b, self.wh1.lot_stock_id, 100)
        picking, _w = self._topup(self.whk)
        with self.assertRaises(AccessError):
            self._validate(picking, self.sup)
        self._validate(picking, self.whk)
        self.assertEqual(picking.state, 'done')
        self.v1.invalidate_recordset()
        self.assertEqual(self.v1._dist_van_quantities()[self.prod_a], 10)

    def test_supervisor_keeps_standard_receipts(self):
        """FR-SEC-04 AC: SUP validating a normal receipt is allowed by standard rights."""
        supplier = self.env.ref('stock.stock_location_suppliers')
        picking = self.env['stock.picking'].with_user(self.sup).create({
            'picking_type_id': self.wh1.in_type_id.id, 'location_id': supplier.id, 'location_dest_id': self.wh1.lot_stock_id.id,
            'move_ids': [(0, 0, {'name': 'in', 'product_id': self.prod_c.id, 'product_uom_qty': 2,
                                 'product_uom': self.prod_c.uom_id.id, 'location_id': supplier.id,
                                 'location_dest_id': self.wh1.lot_stock_id.id})]})
        self._validate(picking, self.sup)
        self.assertEqual(picking.state, 'done')

    def test_distribution_links_protected(self):
        """X-06: users cannot create or relabel distribution transfers (also through context defaults)."""
        vals = {'picking_type_id': self.wh1.int_type_id.id, 'location_id': self.wh1.lot_stock_id.id,
                'location_dest_id': self.v1.location_id.id}
        with self.assertRaises(UserError):
            self.env['stock.picking'].with_user(self.whk).create(dict(vals, dist_transfer_kind='load'))
        with self.assertRaises(UserError):
            self.env['stock.picking'].with_user(self.whk).with_context(default_dist_transfer_kind='load').create(vals)
        picking, _w = self._topup(self.whk)
        with self.assertRaises(UserError):
            picking.with_user(self.whk).write({'dist_transfer_kind': 'return'})

    def _van_scrap(self, user, reasons=True):
        return self.env['stock.scrap'].with_user(user).create({
            'product_id': self.prod_a.id, 'scrap_qty': 1, 'location_id': self.v1.location_id.id,
            'dist_scrap_reason_ids': [(6, 0, self.reason.ids)] if reasons else []})

    def test_van_scrap_rules(self):
        """BR-37 / INT-ODOO-03 / FR-STK-06 / SDD-18: WHK saves drafts, SUP/ADM validate; FR-STK-07 (DEC-106):
        a distribution reason is required; ordinary scraps keep standard validation."""
        draft = self._van_scrap(self.whk)
        with self.assertRaises(AccessError) as cm:
            draft.with_user(self.whk).action_validate()
        self.assertIn('Only a Supervisor', str(cm.exception))
        no_reason = self._van_scrap(self.whk, reasons=False)
        with self.assertRaises(UserError):
            no_reason.with_user(self.sup).action_validate()
        draft.with_user(self.sup).action_validate()
        self.assertEqual(draft.state, 'done')
        self.env['stock.quant']._update_available_quantity(self.prod_c, self.wh1.lot_stock_id, 5)
        ordinary = self.env['stock.scrap'].with_user(self.whk).create({'product_id': self.prod_c.id, 'scrap_qty': 1,
                                                                       'location_id': self.wh1.lot_stock_id.id})
        ordinary.with_user(self.whk).action_validate()
        self.assertEqual(ordinary.state, 'done')

    def test_van_inventory_apply_guard(self):
        """Assignment 17: standard apply on a van quant is refused for every role (Apply van count)."""
        quant = self.env['stock.quant'].search([('location_id', '=', self.v1.location_id.id), ('product_id', '=', self.prod_a.id)])
        for user in (self.sup, self.whk, self.adm):
            q = quant.with_user(user).with_context(inventory_mode=True)
            q.inventory_quantity = 3
            with self.assertRaisesRegex(UserError, 'Apply van count', msg=user.login):
                q.action_apply_inventory()
        self.assertEqual(quant.quantity, 4)

    def test_settings_lock_while_bd_open(self):
        """FR-SET-05 (DEC-107): pricelist and Distribution Customer cannot change while a BD is open,
        through the ADM wizard (SE-01) and directly by a Settings administrator (SE-07 Boolean)."""
        other_pl = self.env['product.pricelist'].create({'name': 'Other PL', 'company_id': self.c1.id})
        wiz = self.env['dist.settings.wizard'].with_user(self.adm).create({'dist_pricelist_id': other_pl.id})
        with self.assertRaises(UserError) as cm:
            wiz.action_save()
        self.assertIn('Business Day', str(cm.exception))
        with self.assertRaises(UserError):
            self.c1.with_user(self.sysadmin).write({'dist_customer_id': self.env['res.partner'].create({'name': 'x'}).id})
        self.c1.with_user(self.sysadmin).write({'dist_max_open_days': 5})  # other settings unaffected
        self.bd._dist_system().write({'state': 'closed'})  # FIXTURE-ONLY
        wiz = self.env['dist.settings.wizard'].with_user(self.adm).create({'dist_pricelist_id': other_pl.id})
        wiz.action_save()
        self.assertEqual(self.c1.dist_pricelist_id, other_pl)


@tagged('post_install', '-at_install')
class TestCompanyFactsProbe(DistOpsCommon):
    """Q-S3-04 probe: the close and settings guards need company-wide facts that scoped users
    cannot read. Evidence for proposal A-16; BD close stays unavailable."""

    def test_wh1_supervisor_cannot_see_wh2_blockers(self):
        """A WH1 supervisor evaluating 'all distributor-days of the BD are posted' with its own
        rights sees only WH1 days: the WH2 blocker is invisible, so a guard run with the closer's
        rights would close a BD with an open WH2 day (FR-BD-04 violated)."""
        self._topup(self.whk)                                                       # WH1 day (open)
        wh2_day = self.env['dist.distributor.day'].with_user(self.adm).create({'business_day_id': self.bd.id,
                                                                               'distributor_id': self.d2.id})
        dom = [('business_day_id', '=', self.bd.id), ('state', '!=', 'posted')]
        self.assertEqual(self.env['dist.distributor.day'].with_user(self.adm).search_count(dom), 2)
        self.assertEqual(self.env['dist.distributor.day'].with_user(self.sup).search_count(dom), 1)
        self.assertNotIn(wh2_day, self.env['dist.distributor.day'].with_user(self.sup).search(dom))
        groups = self.env['dist.distributor.day'].with_user(self.sup).read_group(dom, ['state'], ['state'])
        self.assertEqual(sum(g['state_count'] for g in groups), 1, 'aggregates are scoped too')
        with self.assertRaises(UserError):
            self.bd.with_user(self.sup).action_close()                               # stays unavailable
        self.assertEqual(self.bd.with_user(self.adm).distributor_day_count, 2)

    def test_settings_admin_path_se07(self):
        """FR-SET-05 / SE-07 (DEC-107): a Settings administrator without a distribution role cannot
        read Business Days, yet the guard is evaluated: refused while a BD is open (no BD named),
        allowed once none is open. Unchanged values pass; another company's open BD is ignored."""
        BD = self.env['dist.business.day']
        self.assertFalse(BD.with_user(self.sysadmin).check_access_rights('read', raise_exception=False))
        pricelist = self.env['product.pricelist'].create({'name': 'P', 'company_id': self.c1.id})
        with self.assertRaises(UserError) as cm:
            self.c1.with_user(self.sysadmin).write({'dist_pricelist_id': pricelist.id})
        self.assertNotIn(self.bd.name, str(cm.exception), 'no record is named')
        self.c1.with_user(self.sysadmin).write({'dist_pricelist_id': self.c1.dist_pricelist_id.id})  # unchanged
        self.bd._dist_system().write({'state': 'closed'})  # FIXTURE-ONLY
        self.c1.with_user(self.sysadmin).write({'dist_pricelist_id': pricelist.id})
        self.assertEqual(self.c1.dist_pricelist_id, pricelist)
        with self.assertRaises(AccessError):                    # SE-07 is not reachable for other callers
            self.c1.with_user(self.sup).write({'dist_pricelist_id': self.pl1.id})

    def test_se07_scope_and_shape(self):
        """SE-07 returns a Boolean for exactly one company; a scoped supervisor's view does not limit
        it (a WH2-only BD fact is still counted company-wide) and other companies are ignored."""
        BD = self.env['dist.business.day']
        self.assertIs(BD.with_user(self.sysadmin)._dist_company_has_open_bd(self.c1), True)
        self.assertIs(BD.with_user(self.sysadmin)._dist_company_has_open_bd(self.c2), False)
        with self.assertRaises(ValueError):
            BD._dist_company_has_open_bd(self.c1 | self.c2)

    def test_multi_company_settings_save(self):
        """A save over two companies is refused if either has an open BD; both stay unchanged."""
        customer = self.env['res.partner'].create({'name': 'MC customer'})
        with self.assertRaises(AccessError):                      # no settings authority
            self.c1.with_user(self.whk).write({'dist_customer_id': customer.id})
        sys_both = (self.c1 | self.c2).with_user(self.sysadmin).with_context(allowed_company_ids=(self.c1 | self.c2).ids)
        self.sysadmin.company_ids = [(4, self.c2.id)]
        with self.assertRaises(UserError):
            sys_both.write({'dist_customer_id': customer.id})
        self.assertNotEqual(self.c2.dist_customer_id, customer)

    def test_coordination_rows_not_directly_writable(self):
        """M-19 (DEC-107): ADM, SUP, Settings administrators and Access Rights users cannot create,
        write or delete coordination rows directly."""
        state = self.env['dist.company.state'].search([('company_id', '=', self.c1.id)])
        for user in (self.adm, self.sup, self.sysadmin, self.erp_mgr):
            State = self.env['dist.company.state'].with_user(user)
            with self.assertRaises(UserError, msg=user.login):
                State.create({'company_id': self.c2.id})
            with self.assertRaises(UserError, msg=user.login):
                state.with_user(user).write({'lock_seq': 0})
            with self.assertRaises(UserError, msg=user.login):
                state.with_user(user).unlink()
        self.assertTrue(state.exists())


@tagged('post_install', '-at_install')
class TestDayStockActions(DistOpsCommon):
    """FR-STK-03/04 return, FR-STK-05 damaged/lost, SM-02-A1 / FR-DDY-07 Stock done (Q-S3-15)."""

    def _day(self):
        return self.env['dist.distributor.day'].with_user(self.sup).create({'business_day_id': self.bd.id,
                                                                             'distributor_id': self.d1.id})

    def _closing_day(self):
        """DEC-108: Return and Report damaged/lost need Closing or Pending (real Start closing)."""
        day = self._day()
        day.with_user(self.sup).action_start_closing()
        return day

    def test_return_to_warehouse(self):
        """FR-STK-04 / OOS-10 (back to the home warehouse only): Van 4 prod_a → return line 4; keeper reduces to 1 and validates; 3 stay (kept)."""
        day = self._closing_day()
        for user in (self.sup, self.csh, self.aud):
            with self.assertRaises(AccessError, msg=user.login):
                day.with_user(user).action_return_to_wh()
        action = day.with_user(self.whk).action_return_to_wh()
        picking = self.env['stock.picking'].browse(action['res_id'])
        self.assertEqual((picking.state, picking.dist_transfer_kind, picking.dist_distributor_day_id, picking.location_id,
                          picking.location_dest_id), ('draft', 'return', day, self.v1.location_id, self.wh1.lot_stock_id))
        self.assertEqual([(m.product_id, m.product_uom_qty) for m in picking.move_ids], [(self.prod_a, 4.0)])
        p = picking.with_user(self.whk)
        p.move_ids.product_uom_qty = 1
        p.action_confirm()
        p.move_ids.quantity = 1
        p.move_ids.picked = True
        p.button_validate()
        self.assertEqual((picking.state, self.v1._dist_van_quantities()), ('done', {self.prod_a: 3.0}))

    def test_return_refusals(self):
        day = self._closing_day()
        self.env['stock.quant']._update_available_quantity(self.prod_a, self.v1.location_id, -4)
        with self.assertRaises(UserError):
            day.with_user(self.whk).action_return_to_wh()                     # nothing to return
        self.bd._dist_system().write({'state': 'closed'})  # FIXTURE-ONLY
        with self.assertRaises(UserError):
            day.with_user(self.whk).action_report_damaged()

    def test_report_damaged_draft_linked(self):
        """FR-STK-05: the action opens a scrap form from the van, linked to the day; WHK saves a draft.
        A link to a day of another vehicle or a forged BD link is refused."""
        day = self._closing_day()
        action = day.with_user(self.whk).action_report_damaged()
        Scrap = self.env['stock.scrap'].with_user(self.whk).with_context(**action['context'])
        scrap = Scrap.create({'product_id': self.prod_a.id, 'scrap_qty': 1, 'dist_scrap_reason_ids': [(6, 0, self.reason.ids)]})
        self.assertEqual((scrap.state, scrap.location_id, scrap.dist_distributor_day_id, scrap.dist_business_day_id),
                         ('draft', self.v1.location_id, day, self.bd))
        self.assertEqual(day.scrap_ids, scrap)
        with self.assertRaises(UserError):
            self.env['stock.scrap'].with_user(self.whk).create({'product_id': self.prod_a.id, 'scrap_qty': 1,
                                                                'location_id': self.wh1.lot_stock_id.id,
                                                                'dist_distributor_day_id': day.id})
        with self.assertRaises(UserError):
            scrap.with_user(self.whk).write({'location_id': self.wh1.lot_stock_id.id})
        with self.assertRaises(UserError):
            self.env['stock.scrap'].with_user(self.whk).create({'product_id': self.prod_a.id, 'scrap_qty': 1,
                                                                'location_id': self.v1.location_id.id,
                                                                'dist_business_day_id': self.bd.id})

    def test_stock_done(self):
        """SM-02-A1: WHK/ADM; G1 state; G2 sold done; G4 confirmation re-evaluated on the server;
        kept quantities = on-hand per product (new products get lines); no inventory move."""
        day = self._day()
        with self.assertRaises(UserError):
            day.with_user(self.whk).action_stock_done()                      # G1: open
        price = self.c1.dist_pricelist_id._get_product_price(self.prod_a, 1.0)
        self.env['dist.pre.invoice']._dist_create_from_sync(day, {           # a real sale of 1 (staged service)
            'client_uuid': 'sd-%s' % day.id, 'retailer_id': self.rt1.id, 'date_sale': fields.Datetime.now(),
            'lines': [{'product_id': self.prod_a.id, 'qty_entered': 1, 'price_unit_base': price}]})
        day.with_user(self.whk).action_start_closing()                      # real Start closing (assignment 17)
        for user in (self.sup, self.csh):
            with self.assertRaises(AccessError, msg=user.login):
                day.with_user(user).action_stock_done()
        sold = day._dist_sold_picking()
        with self.assertRaises(UserError):
            day.with_user(self.whk).action_stock_done()                      # G2 / BR-34
        sold.move_ids.quantity = 1
        sold.move_ids.picked = True
        sold.with_user(self.whk).button_validate()
        self.env['stock.quant']._update_available_quantity(self.prod_b, self.v1.location_id, 2)  # new product
        draft = self.env['stock.scrap'].with_user(self.whk).create({'product_id': self.prod_a.id, 'scrap_qty': 1,
                                                                    'location_id': self.v1.location_id.id})
        moves_before = self.env['stock.move'].search_count([('is_inventory', '=', True)])
        action = day.with_user(self.whk).action_stock_done()                 # G4 → confirmation wizard
        self.assertEqual(action['res_model'], 'dist.stock.done.wizard')
        self.assertFalse(day.stock_done)
        wizard = self.env['dist.stock.done.wizard'].browse(action['res_id'])
        with self.assertRaises(AccessError):
            wizard.with_user(self.sup).action_confirm()
        wizard.with_user(self.whk).action_confirm()
        self.assertEqual((day.stock_done, day.stock_done_by_id, day.state), (True, self.whk, 'cleared'))  # Step 5: zero-cash day clears (SM-02-T04)
        self.assertEqual({(l.product_id, l.opening_qty, l.kept_qty) for l in day.line_ids},
                         {(self.prod_a, 4.0, 3.0), (self.prod_b, 0.0, 2.0)})
        self.assertEqual(self.env['stock.move'].search_count([('is_inventory', '=', True)]), moves_before)
        self.assertEqual(draft.state, 'draft')
        with self.assertRaises(UserError):
            day.with_user(self.whk).action_stock_done()                      # already set

    def test_stock_done_without_warning_and_changed_situation(self):
        day = self._day()
        day._dist_system().write({'state': 'pending'})  # FIXTURE-ONLY
        day.with_user(self.adm).action_stock_done()                          # no G4 → applied at once
        self.assertTrue(day.stock_done)
        day2 = self.env['dist.distributor.day'].with_user(self.adm).create({'business_day_id': self.bd.id,
                                                                            'distributor_id': self.d2.id})
        day2._dist_system().write({'state': 'closing'})  # FIXTURE-ONLY
        with self.assertRaises(UserError):                                    # G4 appeared after a check without warning
            self.env['stock.scrap'].with_user(self.whk).create({'product_id': self.prod_a.id, 'scrap_qty': 1,
                                                                'location_id': self.v2.location_id.id}) and \
                day2.with_user(self.adm)._dist_apply_stock_done(confirmed=False)
        self.assertFalse(day2.stock_done)
