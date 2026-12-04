"""Scope and coding conformance: SRS Part 01/02 design constraints (CON-D-*), out-of-scope items (OOS-*), Part 16
coding rules (IG-01 … IG-04), Part 13 maintainability and upgradability (NFR-MNT-01, NFR-UPG-01/02) and the general
rules of Part 03 (L-NOTE-03-4/6/7). Static checks read the module source; runtime checks use the registry and the
shared fixtures. Out-of-scope items are checked by absence: nothing in the module provides them."""
import ast
import inspect
import os
import re

from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from .common import DistCommon
from .test_static import MODULE_DIR, _sources
from .test_step4 import Step4Common

OWN = 'odoo.addons.dist_van_sales.'

# Part 03 "Extensions of standard models": the only stored computed / related fields on standard models.
STORED_COMPUTED_ON_STANDARD = {
    ('stock.location', 'dist_vehicle_id'),          # X-05 C S
    ('account.payment', 'dist_distributor_day_id'),  # X-19 C S
    ('account.payment', 'dist_warehouse_id'),        # X-20 R S
}
# Part 10: the report models are SQL views (_auto = False), the only views the module creates.
REPORT_VIEWS = {'dist.report.daily.stock', 'dist.report.van.stock', 'dist.report.retailer.aging',
                'dist.report.sales', 'dist.report.damaged'}
# Part 03 M-09 / M-10 "company_id: No (global allowed)", and the DEC-106 scrap reason built on the same mixin.
GLOBAL_ALLOWED = {'dist.cash.reason', 'dist.cancel.reason', 'dist.scrap.reason'}
# Technical models that are not business models (Part 03 M-20, DEC-113): no company
TECHNICAL = {'dist.login.attempt'}
# Helpers that receive an already translated message from their callers (IG-03).
MESSAGE_HELPERS = {'_dist_check_groups': 'message', '_dist_check_stock_action': 0, '_dist_lock_and_check_empty': 0,
                   '_check': 1}
ERRORS = ('UserError', 'ValidationError', 'AccessError', 'RedirectWarning')


def _trees():
    for rel, path in _sources():
        with open(path, encoding='utf-8') as fh:
            yield rel, ast.parse(fh.read())


def _own_classes(model_cls):
    return [k for k in model_cls.__mro__ if k.__module__.startswith(OWN)]


@tagged('post_install', '-at_install')
class TestScopeConformanceStatic(DistCommon):

    def _dist_models(self):
        return sorted(name for name in self.env.registry if name.startswith('dist.'))

    def test_con_d_01_overrides_call_super(self):
        """CON-D-01 / IG-01 / NFR-MNT-01 / OOS-03: standard models are extended only with ``_inherit``, and every
        method the module defines on a standard model that overrides another module's method calls ``super()``."""
        checked = 0
        for name in self.env.registry:
            if name.startswith('dist.'):
                continue
            mro = type(self.env[name]).__mro__
            for own in _own_classes(type(self.env[name])):
                if (vars(own).get('_name') or '').startswith('dist.'):
                    pass   # a module mixin mixed into the extension; its overrides are checked below as well
                else:
                    inherit = vars(own).get('_inherit')
                    self.assertIn(name, [inherit] if isinstance(inherit, str) else (inherit or []),
                                  '%s is not an _inherit extension of %s' % (own, name))
                later = [k for k in mro[mro.index(own) + 1:] if not k.__module__.startswith(OWN)]
                for attr, fn in vars(own).items():
                    if not inspect.isfunction(fn) or not any(attr in vars(k) for k in later):
                        continue
                    checked += 1
                    self.assertIn('super(', inspect.getsource(fn), '%s.%s overrides without super()' % (name, attr))
        self.assertGreater(checked, 10)

    def test_con_d_02_no_monkey_patching(self):
        """CON-D-02 / NFR-MNT-01: no monkey patching (no module-level attribute assignment, no ``setattr``), no
        JavaScript ``patch()`` of standard components, and raw SQL never writes to a standard table."""
        for rel, tree in _trees():
            for node in tree.body:
                targets = node.targets if isinstance(node, ast.Assign) else (
                    [node.target] if isinstance(node, (ast.AugAssign, ast.AnnAssign)) else [])
                self.assertFalse([t for t in targets if isinstance(t, ast.Attribute)], rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and getattr(node.func, 'id', None) == 'setattr':
                    self.fail('setattr() in %s line %s' % (rel, node.lineno))
        for rel, path in _sources():
            for line in open(path, encoding='utf-8'):
                if 'cr.execute(' not in line:
                    continue
                for table in re.findall(r'(?:INSERT INTO|UPDATE|DELETE FROM)\s+([a-z_]+)', line):
                    self.assertTrue(table.startswith('dist_'), '%s writes %s' % (rel, table))
        js_dir = os.path.join(MODULE_DIR, 'static', 'src')
        for base, _dirs, files in os.walk(js_dir):
            for name in files:
                if name.endswith('.js'):
                    src = open(os.path.join(base, name), encoding='utf-8').read()
                    self.assertNotIn('@web/core/utils/patch', src, name)

    def test_con_d_03_access_only_through_standard_mechanisms(self):
        """CON-D-03 / OOS-13: security only through ``res.groups``, ``ir.model.access`` and ``ir.rule``. The module
        overrides none of the ORM access checks and defines no permission model of its own."""
        checks = ('check_access_rights', 'check_access_rule', '_apply_ir_rules', 'check_field_access_rights',
                  '_filter_access_rules', '_filter_access_rules_python', '_check_access')
        for name in self.env.registry:
            for own in _own_classes(type(self.env[name])):
                self.assertFalse(set(checks) & set(vars(own)), '%s overrides an access check' % own)
        for name in self._dist_models():
            self.assertFalse(re.search(r'role|permission|privilege|\bacl\b', name), name)

    def test_con_d_04_retailers_are_not_partners(self):
        """CON-D-04 / OOS-21: a retailer is its own model, neither a ``res.partner`` nor linked to one."""
        Retailer = self.env['dist.retailer']
        self.assertNotIn('res.partner', Retailer._inherits)
        self.assertNotIn('res.partner', [Retailer._inherit] if isinstance(Retailer._inherit, str) else Retailer._inherit)
        own = [f for f in Retailer._fields.values()       # the mail.thread followers and activities are standard
               if f.comodel_name == 'res.partner' and not f.name.startswith(('message_', 'activity_'))]
        self.assertFalse(own)

    def test_con_d_05_no_fleet(self):
        """CON-D-05 / OOS-15: no dependency on ``fleet``, direct or indirect; vehicles are module records."""
        module = self.env['ir.module.module'].search([('name', '=', 'dist_van_sales')])
        seen, todo = set(), [module]
        while todo:
            mod = todo.pop()
            for dep in mod.dependencies_id:
                if dep.name not in seen:
                    seen.add(dep.name)
                    todo.extend(dep.depend_id)
        self.assertNotIn('fleet', seen)
        self.assertTrue({'stock', 'sale_stock', 'account'} <= seen)
        Vehicle = self.env['dist.vehicle']
        self.assertFalse([f for f in Vehicle._fields.values() if (f.comodel_name or '').startswith('fleet.')])

    def test_con_d_08_documentation(self):
        """CON-D-08 / NFR-MNT-04: manifest summary and description, ``README.rst``, ``static/description/index.html``
        and a ``_description`` on every module model (the docstring citations are checked by IG-07's tool)."""
        manifest = ast.literal_eval(open(os.path.join(MODULE_DIR, '__manifest__.py'), encoding='utf-8').read())
        self.assertTrue(manifest['summary'] and manifest['description'])
        for rel in ('README.rst', 'static/description/index.html'):
            path = os.path.join(MODULE_DIR, rel)
            self.assertTrue(os.path.isfile(path) and os.path.getsize(path) > 200, rel)
        for name in self._dist_models():
            desc = self.env[name]._description
            self.assertTrue(desc and desc != name, name)

    def test_ig_03_errors_are_translatable(self):
        """IG-03: every business error the module raises carries a message wrapped with ``_()``. A helper may pass
        on a message parameter; then each of its callers passes a ``_()`` string."""
        helper_calls = 0
        for rel, tree in _trees():
            params = {}
            for fn in ast.walk(tree):
                if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    names = {a.arg for a in fn.args.args + fn.args.kwonlyargs}
                    for node in ast.walk(fn):
                        params[id(node)] = names
            for node in ast.walk(tree):
                if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call):
                    func = node.exc.func
                    if (getattr(func, 'id', None) or getattr(func, 'attr', None)) not in ERRORS + ('DistSyncError',):
                        continue
                    args = node.exc.args
                    if getattr(func, 'id', None) == 'DistSyncError':
                        msg = args[1] if len(args) > 1 else None
                    else:
                        msg = args[0] if args else None
                    ok = isinstance(msg, ast.Call) and getattr(msg.func, 'id', None) in ('_', '_lt')
                    if not ok and msg is not None:
                        used = {n.id for n in ast.walk(msg) if isinstance(n, ast.Name)}
                        ok = bool(used & params.get(id(node), set()) & {'message'})
                    self.assertTrue(ok, '%s line %s: untranslated %s' % (rel, node.lineno, ast.unparse(msg) if msg else ''))
                if isinstance(node, ast.Call):
                    name = getattr(node.func, 'attr', None) or getattr(node.func, 'id', None)
                    if name not in MESSAGE_HELPERS or (name == '_check' and rel != 'wizards/cancel_wizards.py'):
                        continue
                    pos = MESSAGE_HELPERS[name]
                    if isinstance(pos, int):
                        msg = node.args[pos] if len(node.args) > pos else None
                    else:
                        msg = next((k.value for k in node.keywords if k.arg == pos), None)
                    if msg is None:
                        continue   # the helper's own translated default
                    helper_calls += 1
                    self.assertTrue(isinstance(msg, ast.Call) and getattr(msg.func, 'id', None) == '_',
                                    '%s line %s: %s without _()' % (rel, node.lineno, name))
        self.assertGreater(helper_calls, 20)

    def test_ig_04_monetary_and_quantity_rounding(self):
        """IG-04: no Python ``round()``; every ``float_compare`` / ``float_is_zero`` / ``float_round`` passes the
        currency or UoM precision."""
        for rel, tree in _trees():
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                name = getattr(node.func, 'id', None) or getattr(node.func, 'attr', None)
                if isinstance(node.func, ast.Name) and name == 'round':
                    self.fail('round() in %s line %s' % (rel, node.lineno))
                if name in ('float_compare', 'float_is_zero', 'float_round'):
                    self.assertTrue({k.arg for k in node.keywords} & {'precision_rounding', 'precision_digits'},
                                    '%s line %s' % (rel, node.lineno))

    def test_nfr_upg_02_no_extra_stored_computes_or_views(self):
        """NFR-UPG-02: the only stored computed or related fields on standard models are X-05, X-19 and X-20, and
        the only SQL views are the Part 10 report models."""
        found = set()
        for name in self.env.registry:
            if name.startswith('dist.') or self.env[name]._abstract:
                continue
            for fname, field in self.env[name]._fields.items():
                if fname.startswith('dist_') and field.store and (field.compute or field.related):
                    found.add((name, fname))
        self.assertEqual(found, STORED_COMPUTED_ON_STANDARD)
        views = {n for n in self._dist_models() if not self.env[n]._auto and not self.env[n]._abstract
                 and not self.env[n]._transient}
        self.assertEqual(views, REPORT_VIEWS)
        for rel, path in _sources():
            if 'CREATE OR REPLACE VIEW' in open(path, encoding='utf-8').read():
                self.assertEqual(rel, 'models/reports.py')

    def test_nfr_upg_01_community_dependencies_only(self):
        """NFR-UPG-01 (Community part): every module in the dependency closure is a Community module (LGPL-3), so
        the same addon installs on Enterprise without an Enterprise-only dependency. Enterprise itself is not run
        here (no licensed runtime)."""
        module = self.env['ir.module.module'].search([('name', '=', 'dist_van_sales')])
        seen, todo = set(), [module]
        while todo:
            for dep in todo.pop().dependencies_id:
                if dep.depend_id and dep.depend_id not in seen:
                    seen.add(dep.depend_id)
                    todo.append(dep.depend_id)
        for mod in seen:
            self.assertEqual(mod.license, 'LGPL-3', mod.name)

    def test_l_note_03_4_company_on_business_models(self):
        """L-NOTE-03-4: every ``dist.*`` business model has a required ``company_id`` to ``res.company``, except the
        reasons stated "global allowed" (M-09, M-10, DEC-106); master data created in forms default to the current
        company. Report views carry the company for their rules (Part 10)."""
        for name in self._dist_models():
            model = self.env[name]
            if model._abstract or model._transient or name in TECHNICAL:
                continue
            field = model._fields.get('company_id')
            self.assertTrue(field and field.comodel_name == 'res.company', name)
            if name in GLOBAL_ALLOWED or name in REPORT_VIEWS:
                self.assertFalse(field.required, name)
                continue
            self.assertTrue(field.required or (field.related and field.store), name)
        for name in ('dist.region', 'dist.retailer', 'dist.distributor', 'dist.vehicle', 'dist.device',
                     'dist.load.template'):
            self.assertEqual(self.env[name].default_get(['company_id'])['company_id'], self.env.company.id, name)

    def test_l_note_03_7_monetary_currency_stored(self):
        """L-NOTE-03-7: every module model with a Monetary field stores its ``currency_id`` (the distribution
        pricelist currency at creation, set by the creating service)."""
        for name in self._dist_models():
            model = self.env[name]
            if model._abstract or model._transient or not model._auto:
                continue
            monetary = [f for f in model._fields.values() if f.type == 'monetary']
            if monetary:
                currency = model._fields.get('currency_id')
                stored = currency and (currency.store or (currency.related and currency.related_field.store))
                self.assertTrue(stored, name)   # a line uses its document's stored currency (M-16)

    def test_out_of_scope_items_absent(self):
        """OOS-01, OOS-02, OOS-06, OOS-08, OOS-09, OOS-11, OOS-14, OOS-16, OOS-17, OOS-19, OOS-23, OOS-24, OOS-25,
        OOS-26, OOS-27, OOS-28, OOS-30: nothing in the module provides these items."""
        models = self._dist_models()
        names = ' '.join(models)
        fields_all = {(m, f) for m in models for f in self.env[m]._fields}
        with self.subTest('OOS-01 data migration'):
            self.assertFalse(re.search(r'import|migrat', names))
        with self.subTest('OOS-02 continuous GPS tracking'):
            gps = {m for m, f in fields_all if re.search(r'(^|_)(lat|lng|latitude|longitude|gps)(_|$)', f)}
            self.assertEqual(gps, {'dist.pre.invoice', 'dist.collection', 'dist.retailer'})
            self.assertFalse(re.search(r'track|position|gps', names))
        with self.subTest('OOS-06 sync-mode setting'):
            self.assertFalse([x for x in fields_all if 'sync_mode' in x[1]])
            self.assertNotIn('dist_sync_mode', self.env['res.company']._fields)
        with self.subTest('OOS-09 / OOS-17 no automatic accounting'):
            for rel, path in _sources():
                src = open(path, encoding='utf-8').read()
                self.assertNotIn("['account.move'].create", src, rel)
                self.assertNotIn('_create_invoices(', src, rel)
                for line in src.splitlines():
                    if '.action_post(' in line:
                        self.assertIn('super(', line, rel)     # only extensions of the standard button
            crons = self.env['ir.model.data'].search([('module', '=', 'dist_van_sales'), ('model', '=', 'ir.cron')])
            self.assertEqual(set(crons.mapped('name')), {'ir_cron_dist_overdue_bd', 'ir_cron_dist_login_attempt_purge',
                                                         'ir_cron_dist_unsynced_devices'})
        with self.subTest('OOS-11 wholesale'):
            self.assertFalse(re.search(r'wholesal', names + ' '.join(f for _m, f in fields_all)))
        with self.subTest('OOS-14 mobile self-registration'):
            # Step 7 (DEC-113): the only routes are the authenticated API; none registers an account
            module = self.env['ir.module.module'].search([('name', '=', 'dist_van_sales')])
            self.assertNotIn('auth_signup', module.dependencies_id.mapped('name'))
            for rel, path in _sources():
                for route in re.findall(r"http\.route\(([^)]*)\)", open(path, encoding='utf-8').read()):
                    self.assertIn("BASE + '/", route, rel)
                    self.assertFalse(re.search(r'signup|register|sign_up', route), route)
        with self.subTest('OOS-16 capacity limits'):
            self.assertFalse([f for f in self.env['dist.vehicle']._fields if re.search(r'weight|volume|capacity', f)])
        with self.subTest('OOS-19 reopening a closed Business Day'):
            self.assertFalse([a for a in dir(type(self.env['dist.business.day'])) if 'reopen' in a])
        with self.subTest('OOS-23 module holiday list'):
            self.assertFalse(re.search(r'holiday|calendar', names))
        with self.subTest('OOS-24 region levels and warehouse links'):
            region = self.env['dist.region']._fields
            self.assertFalse([f for f in region.values() if f.comodel_name in ('stock.warehouse', 'dist.region')])
        with self.subTest('OOS-25 visit order and journey plans'):
            self.assertFalse([f for f in self.env['dist.retailer']._fields if re.search(r'sequence|visit|route|journey', f)])
            self.assertFalse(re.search(r'route|journey|visit', names))
        with self.subTest('OOS-26 cash count by denomination'):
            self.assertFalse(re.search(r'denomination|banknote', names + ' '.join(f for _m, f in fields_all)))
        with self.subTest('OOS-27 shipped import templates'):
            for base, _dirs, files in os.walk(MODULE_DIR):
                for name in files:
                    rel = os.path.relpath(os.path.join(base, name), MODULE_DIR).replace(os.sep, '/')
                    if name.endswith(('.xlsx', '.xls', '.csv', '.ods')):
                        self.assertEqual(rel, 'security/ir.model.access.csv')
        with self.subTest('OOS-08 / OOS-28 printouts'):
            reports = self.env['ir.model.data'].search([('module', '=', 'dist_van_sales'),
                                                        ('model', '=', 'ir.actions.report')])
            self.assertEqual(set(reports.mapped('name')), {'action_report_daily_distribution'})   # RPT-01 only
        with self.subTest('OOS-30 approval object for Damaged/Lost'):
            self.assertFalse(re.search(r'damage|scrap\.approv', ' '.join(m for m in models if m not in REPORT_VIEWS)))
            self.assertIn('stock.scrap', self.env)


@tagged('post_install', '-at_install')
class TestScopeConformanceOperations(Step4Common):

    def _assert_refused(self, call):
        try:
            with self.env.cr.savepoint():
                call()
        except (UserError, AccessError):
            return
        self.fail('not refused')

    def test_ig_02_states_change_only_through_actions(self):
        """IG-02 / L-NOTE-03-6: a state is changed only by its ``action_*`` method. A direct write of a state field
        is refused even for the Distribution Admin, and module documents cannot be deleted."""
        inv = self._sale(2)
        col = self._collect(inv, 1.0)
        rows = [
            (self.bd, 'state', 'closed'), (self.day, 'state', 'cleared'), (inv, 'state', 'cancelled'),
            (col, 'state', 'cancelled'), (self.dev_c, 'state', 'blocked'), (self.d2, 'account_state', 'deactivated'),
            (self.rt_ta, 'approval_state', 'approved'),
        ]
        for record, field, value in rows:
            record = self.env[record._name].browse(record.id)   # as an RPC call: no fixture context
            if record[field] == value:   # always attempt a real change
                value = next(v for v, _l in record._fields[field]._description_selection(self.env) if v != record[field])
            for user in (self.adm, self.sup):
                with self.subTest(model=record._name, field=field, user=user.login):
                    self._assert_refused(lambda: record.with_user(user).write({field: value}))
            self.assertNotEqual(record[field], value)
        for record in (inv, col, self.bd):   # a distributor-day may be discarded while empty (FR-DDY-03)
            with self.subTest(unlink=record._name):
                self._assert_refused(lambda: record.with_user(self.adm).unlink())

    def test_oos_20_standard_delivery_type_unchanged(self):
        """OOS-20: initializing a warehouse creates the separate Distribution Delivery operation type and leaves the
        warehouse's standard Delivery Orders type exactly as it was."""
        wh = self.env['stock.warehouse'].create({'name': 'OOS-20 WH', 'code': 'OO20', 'company_id': self.c1.id})
        out = wh.out_type_id
        keys = ['name', 'code', 'sequence_code', 'default_location_src_id', 'default_location_dest_id', 'active',
                'warehouse_id', 'company_id', 'return_picking_type_id']
        before = out.read(keys)
        cfg = self.env['dist.warehouse.config'].create({'warehouse_id': wh.id})
        cfg.with_user(self.adm).action_initialize()
        self.assertTrue(cfg.delivery_picking_type_id)
        self.assertNotEqual(cfg.delivery_picking_type_id, out)
        self.assertEqual(out.read(keys), before)
        self.assertEqual(wh.out_type_id, out)
