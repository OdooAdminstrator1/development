"""DEC-119 (P-119-01 (a)): FR-TPL-01 template archive in every warehouse through SE-35 ``load_template.default_use``;
an archived template cannot become a vehicle's default; archive and default assignment serialized."""
import psycopg2

from odoo.exceptions import AccessError, UserError
from odoo.service.model import retrying
from odoo.tests import tagged
from odoo.tools import mute_logger

from .test_step6 import Step6Common
from .test_stock_lock_integration import _LockFixture

HIDDEN = 'The template is the default of 1 other vehicle(s) you cannot access; choose another default first.'


@tagged('post_install', '-at_install')
class TestDec119TemplateArchive(Step6Common):
    """FR-TPL-01, SE-35, NFR-USE-02 (blockers outside the caller's access are counted, never named)."""

    def _paths(self, template):
        return (lambda: template.write({'active': False}), template.action_archive, template.toggle_active)

    def test_scoped_keeper_refused_on_every_archive_path(self):
        """SE-35: a WH1 keeper cannot archive the default template of the active WH2 vehicle, through write, Archive
        or toggle; the refusal is the count only (no name, plate or id of the WH2 vehicle)."""
        self.assertEqual((self.v2.default_template_id, self.v2.home_warehouse_id), (self.tpl2, self.wh2))
        self.assertFalse(self.env['dist.vehicle'].with_user(self.whk).search([('id', '=', self.v2.id)]))
        for path in self._paths(self.tpl2.with_user(self.whk)):
            with self.assertRaises(UserError) as cm:
                path()
            self.assertEqual(str(cm.exception), HIDDEN)
            self.assertTrue(self.tpl2.active)

    def test_readable_vehicles_are_named(self):
        """The keeper's own vehicle is named; ADM, who reads every vehicle, sees the WH2 vehicle's name."""
        with self.assertRaisesRegex(UserError, 'The template is the default of %s; choose' % self.v1.display_name):
            self.tpl1.with_user(self.whk).action_archive()
        with self.assertRaises(UserError) as cm:
            self.tpl2.with_user(self.adm).action_archive()
        self.assertIn(self.v2.display_name, str(cm.exception))
        self.assertNotIn('cannot access', str(cm.exception))
        with self.assertRaises(UserError) as cm:
            (self.tpl1 | self.tpl2).with_user(self.whk).action_archive()
        self.assertEqual(str(cm.exception), 'The template is the default of %s, 1 other vehicle(s) you cannot access; '
                                            'choose another default first.' % self.v1.display_name)

    def test_unused_template_is_archived(self):
        """FR-TPL-01 unchanged: the keeper still archives a template no active vehicle uses."""
        spare = self.env['dist.load.template'].with_user(self.whk).create({'name': 'Spare', 'line_ids': [
            (0, 0, {'product_id': self.prod_a.id, 'quantity': 1})]})
        spare.with_user(self.whk).action_archive()
        self.assertFalse(spare.active)

    def test_rights_and_company_checked_first(self):
        """SE-35 runs only after the caller's write access and the template's company: SUP (read only) and a
        keeper of another company are refused with AccessError, before any count."""
        with self.assertRaises(AccessError):
            self.tpl2.with_user(self.sup).action_archive()
        with self.assertRaises(AccessError):
            self.tpl_c2.with_user(self.whk).write({'active': False})
        self.assertTrue(self.tpl_c2.active)

    def test_archived_template_cannot_become_a_default(self):
        """DEC-119: no active vehicle gets an archived default, by write (WHK, FLD-05) or by create (ADM)."""
        spare = self.env['dist.load.template'].with_user(self.adm).create({'name': 'Old', 'line_ids': [
            (0, 0, {'product_id': self.prod_a.id, 'quantity': 1})]})
        spare.with_user(self.adm).action_archive()
        with self.assertRaisesRegex(UserError, 'The load template Old is archived'):
            self.v1.with_user(self.whk).write({'default_template_id': spare.id})
        with self.assertRaisesRegex(UserError, 'The load template Old is archived'):
            self.env['dist.vehicle'].with_user(self.adm).create({
                'name': 'Van X', 'plate_number': 'DEC-119', 'home_warehouse_id': self.wh1.id,
                'default_template_id': spare.id})
        self.assertEqual(self.v1.default_template_id, self.tpl1)


class _TemplateRaceBase(_LockFixture):
    """Helpers for the template races (no tests of its own)."""

    def _spare(self):
        with self.registry.cursor() as cr:
            env = self._env(cr)
            tpl = env['dist.load.template'].create({'name': 'LI spare', 'company_id': self.ids_['company'], 'line_ids': [
                (0, 0, {'product_id': self.ids_['product'], 'quantity': 1})]})
            cr.commit()
            return tpl.id

    def _archive(self, env, tpl_id):
        env['dist.load.template'].browse(tpl_id).write({'active': False})
        env.flush_all()

    def _assign(self, env, tpl_id):
        env['dist.vehicle'].browse(self.ids_['van3']).write({'default_template_id': tpl_id})
        env.flush_all()

    def _stale(self, first, second):
        """B takes its snapshot, A runs ``first`` and commits; B's ``second`` fails with 40001 and its retry is
        refused with UserError. Returns the retry's message."""
        tpl_id = self._spare()
        cr_a, cr_b = self.registry.cursor(), self.registry.cursor()
        try:
            env_b = self._env(cr_b, self.ids_['adm'])
            env_b['dist.vehicle'].browse(self.ids_['van3']).default_template_id.id      # B's snapshot
            first(self._env(cr_a, self.ids_['adm']), tpl_id)
            cr_a.commit()
            with mute_logger('odoo.sql_db'), self.assertRaises(psycopg2.errors.SerializationFailure):
                second(env_b, tpl_id)
            cr_b.rollback()
            env_b.invalidate_all()
            with mute_logger('odoo.service.model', 'odoo.sql_db'), self.assertRaises(UserError) as cm:
                retrying(lambda: second(env_b, tpl_id), env_b)
            return str(cm.exception), tpl_id
        finally:
            self._close(cr_a, cr_b)

    def _state(self, tpl_id):
        with self.registry.cursor() as cr:
            env = self._env(cr)
            tpl = env['dist.load.template'].with_context(active_test=False).browse(tpl_id)
            return tpl.active, env['dist.vehicle'].browse(self.ids_['van3']).default_template_id.id



@tagged('post_install', '-at_install', 'dist_concurrency')
class TestTemplateArchiveConcurrency(_TemplateRaceBase):
    """DEC-119: archive (SE-35 share locks on the vehicles) and default assignment (share lock on the template)
    serialized, with committed interleavings on disposable databases."""

    def test_assignment_after_a_committed_archive(self):
        msg, tpl_id = self._stale(self._archive, self._assign)
        self.assertIn('is archived', msg)
        self.assertEqual(self._state(tpl_id), (False, self.ids_['tpl']))       # the vehicle keeps its active default

    def test_archive_after_a_committed_assignment(self):
        msg, tpl_id = self._stale(self._assign, self._archive)
        self.assertIn('The template is the default of', msg)
        self.assertEqual(self._state(tpl_id), (True, tpl_id))                   # the template stays active

    def test_open_assignment_blocks_the_archive(self):
        """A has assigned the default and not committed: B's archive waits on the vehicle row (SE-35 share lock)."""
        tpl_id = self._spare()
        cr_a = self.registry.cursor()
        try:
            self._assign(self._env(cr_a, self.ids_['adm']), tpl_id)
            self._assert_blocked(lambda env: self._archive(env(user=self.ids_['adm']), tpl_id))
        finally:
            self._close(cr_a)

    def test_open_archive_blocks_the_assignment(self):
        """A has archived and not committed: B's assignment waits on the template row (share lock)."""
        tpl_id = self._spare()
        cr_a = self.registry.cursor()
        try:
            self._archive(self._env(cr_a, self.ids_['adm']), tpl_id)
            self._assert_blocked(lambda env: self._assign(env(user=self.ids_['adm']), tpl_id))
        finally:
            self._close(cr_a)


@tagged('post_install', '-at_install')
class TestAsm01RouteIndependence(Step6Common):
    """ASM-01 (backend part): the module's Distribution Delivery route is independent of the warehouse's own
    reception and delivery steps."""

    def test_day_so_delivery_ignores_multi_step_warehouse(self):
        self.wh1.write({'reception_steps': 'three_steps', 'delivery_steps': 'pick_pack_ship'})   # FIXTURE-ONLY
        config = self.env['dist.warehouse.config'].search([('warehouse_id', '=', self.wh1.id)])
        self._sale(2)
        self._clear()
        action = self._create_day_so()
        order = self.env['sale.order'].search(action['domain'])
        order.with_user(self.sup).action_confirm()
        pickings = order.picking_ids
        self.assertEqual(len(pickings), 1)                                   # one step, not pick / pack / ship
        self.assertEqual((pickings.picking_type_id, pickings.location_id),
                         (config.delivery_picking_type_id, config.delivery_location_id))
        self.assertEqual(pickings.location_dest_id, self.env.ref('stock.stock_location_customers'))
        self.assertEqual((self.wh1.reception_steps, self.wh1.delivery_steps), ('three_steps', 'pick_pack_ship'))


@tagged('post_install', '-at_install')
class TestDec120CreationPaths(Step6Common):
    """DEC-120 / FR-TPL-01: every supported vehicle creation path reaches the template guard; the lock revision is a
    coordination counter only."""

    def _archived(self):
        tpl = self.env['dist.load.template'].with_user(self.adm).create({'name': 'Retired', 'line_ids': [
            (0, 0, {'product_id': self.prod_a.id, 'quantity': 1})]})
        tpl.with_user(self.adm).action_archive()
        return tpl

    def _vehicles_and_locations(self, plate):
        return (self.env['dist.vehicle'].with_context(active_test=False).search_count([('plate_number', '=', plate)]),
                self.env['stock.location'].with_context(active_test=False).search_count([('name', '=', plate)]))

    def test_create_and_import_refuse_an_archived_default(self):
        tpl = self._archived()
        vals = {'name': 'Van R', 'plate_number': 'RET-01', 'home_warehouse_id': self.wh1.id, 'default_template_id': tpl.id}
        with self.assertRaisesRegex(UserError, 'The load template Retired is archived'):
            self.env['dist.vehicle'].with_user(self.adm).create(dict(vals))
        result = self.env['dist.vehicle'].with_user(self.adm).load(
            ['name', 'plate_number', 'home_warehouse_id/.id', 'default_template_id/.id'],
            [['Van R', 'RET-01', str(self.wh1.id), str(tpl.id)]])                # import (Odoo load) calls create
        self.assertFalse([i for i in result['ids'] or [] if i])
        self.assertTrue(any('is archived' in m['message'] for m in result['messages']), result['messages'])
        self.assertEqual(self._vehicles_and_locations('RET-01'), (0, 0))

    def test_copy_is_not_a_creation_path(self):
        """A copy carries the system-owned location and is refused before any record exists."""
        before = self.env['dist.vehicle'].with_context(active_test=False).search_count([])
        with self.assertRaisesRegex(UserError, 'set by the system only'):
            self.v1.with_user(self.adm).copy({'plate_number': 'CPY-01'})
        self.assertEqual(self.env['dist.vehicle'].with_context(active_test=False).search_count([]), before)

    def test_lock_revision_is_coordination_only(self):
        """Creation increments the template's counter by one; no business field, write date or writer changes; users
        cannot write the counter."""
        self.tpl1.flush_recordset()
        before = self.tpl1.read(['dist_lock_seq', 'write_date', 'write_uid', 'name', 'active'])[0]
        self.env['dist.vehicle'].with_user(self.adm).create({
            'name': 'Van C', 'plate_number': 'CRD-01', 'home_warehouse_id': self.wh1.id, 'default_template_id': self.tpl1.id})
        self.tpl1.invalidate_recordset()
        after = self.tpl1.read(['dist_lock_seq', 'write_date', 'write_uid', 'name', 'active'])[0]
        self.assertEqual(after['dist_lock_seq'], before['dist_lock_seq'] + 1)
        self.assertEqual({k: after[k] for k in ('write_date', 'write_uid', 'name', 'active')},
                         {k: before[k] for k in ('write_date', 'write_uid', 'name', 'active')})
        with self.assertRaisesRegex(UserError, 'set by the system only'):
            self.tpl1.with_user(self.adm).write({'dist_lock_seq': 99})


@tagged('post_install', '-at_install', 'dist_concurrency')
class TestTemplateCreationConcurrency(_TemplateRaceBase):
    """DEC-120: vehicle creation with a default and the template archive serialize on the template row, in both commit
    orders; a refused retry leaves no vehicle and no location."""

    def _plate(self):
        import uuid
        return 'NV-%s' % uuid.uuid4().hex[:6]

    def _create_vehicle(self, env, tpl_id, plate):
        env['dist.vehicle'].create({'name': 'LI new van', 'plate_number': plate, 'home_warehouse_id': self.ids_['wh_b'],
                                    'default_template_id': tpl_id, 'company_id': self.ids_['company']})
        env.flush_all()

    def _count(self, plate):
        with self.registry.cursor() as cr:
            env = self._env(cr)
            return (env['dist.vehicle'].with_context(active_test=False).search_count([('plate_number', '=', plate)]),
                    env['stock.location'].with_context(active_test=False).search_count([('name', '=', plate)]))

    def test_committed_vehicle_blocks_the_archive(self):
        plate = self._plate()
        msg, tpl_id = self._stale(lambda env, t: self._create_vehicle(env, t, plate), self._archive)
        self.assertIn('The template is the default of', msg)
        self.assertEqual(self._state(tpl_id)[0], True)                          # the template stays active
        self.assertEqual(self._count(plate), (1, 1))

    def test_committed_archive_blocks_the_creation(self):
        plate = self._plate()
        msg, tpl_id = self._stale(self._archive, lambda env, t: self._create_vehicle(env, t, plate))
        self.assertIn('is archived', msg)
        self.assertEqual(self._state(tpl_id)[0], False)
        self.assertEqual(self._count(plate), (0, 0))                            # no partial vehicle or location

    def test_open_creation_blocks_the_archive(self):
        tpl_id = self._spare()
        cr_a = self.registry.cursor()
        try:
            self._create_vehicle(self._env(cr_a, self.ids_['adm']), tpl_id, self._plate())
            self._assert_blocked(lambda env: self._archive(env(user=self.ids_['adm']), tpl_id))
        finally:
            self._close(cr_a)

    def test_open_archive_blocks_the_creation(self):
        tpl_id = self._spare()
        cr_a = self.registry.cursor()
        try:
            self._archive(self._env(cr_a, self.ids_['adm']), tpl_id)
            self._assert_blocked(lambda env: self._create_vehicle(env(user=self.ids_['adm']), tpl_id, self._plate()))
        finally:
            self._close(cr_a)
