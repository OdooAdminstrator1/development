import ast
import io
import os
import re

from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools.translate import trans_export

MODULE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# IG-06 / Part 08 §8.7 (DEC-101, DEC-103): the only approved elevated calls.
SUDO_ALLOWLIST = {
    ('models/dist_warehouse_config.py', 'action_initialize'): 'SE-02',
    ('wizards/dist_settings_wizard.py', 'action_save'): 'SE-01',
    ('models/dist_vehicle.py', '_dist_create_location'): 'SE-03',            # DEC-101 D2
    ('models/dist_assignment_history.py', '_dist_record_assignment'): 'SE-05',  # DEC-103
    ('models/dist_assignment_history.py', '_dist_record_vehicle_reassignment'): 'SE-05',  # DEC-103/104, W-02
    ('models/dist_vehicle.py', '_dist_archive_location'): 'SE-03',           # FR-VEH-03
    ('models/dist_vehicle.py', '_dist_move_location'): 'SE-03',              # FR-VEH-04
    ('models/van_count.py', '_dist_apply_van_count'): 'SE-06',               # DEC-104, A-17 (gated)
    ('models/dist_business_day.py', '_dist_company_has_open_bd'): 'SE-07',    # DEC-107, FR-SET-05 Boolean
    ('models/day_so_service.py', '_dist_se07_close_facts'): 'SE-07',     # DEC-107/DEC-110, SM-01-T02 close blockers
    ('models/account_payment.py', '_dist_se19_handover_effects'): 'SE-19',   # DEC-109, SM-10-G2/G4
    ('models/account_payment.py', '_dist_se20_collection_effects'): 'SE-20',  # DEC-109, SM-10-G3/G5
    ('models/dist_pre_invoice.py', '_dist_se32_debts'): 'SE-32',          # DEC-112, DEC-113
    ('models/dist_pre_invoice.py', '_dist_create_from_sync'): 'SE-30',    # DEC-113 sequence (SEC-R4 reads before it)
    # DEC-113 (Step 7 API): SE-21 … SE-33, SEC-R4 product/price/stock reads, the two published API parameters
    ('controllers/api.py', '_version_ok'): 'INT-API-G4',
    ('models/dist_api.py', '_se33_token_lookup'): 'SE-33',
    ('models/dist_api.py', '_api_login_device'): 'SE-22',
    ('models/dist_api.py', '_se23_bind'): 'SE-23',
    ('models/dist_api.py', '_se24_issue'): 'SE-24',
    ('models/dist_api.py', '_se24_revoke'): 'SE-24',
    ('models/dist_api.py', '_api_change_password'): 'SE-25',
    ('models/dist_api.py', '_api_me'): 'SEC-R4',
    ('models/dist_api.py', '_se27_heartbeat'): 'SE-27',
    ('models/dist_api.py', '_api_page_size'): 'INT-API-G8',
    ('models/dist_api.py', '_se31_activity'): 'SE-31',
    ('models/dist_api.py', '_api_van_stock'): 'SEC-R4',
    ('models/dist_api.py', '_api_catalog_products'): 'SEC-R4',
    ('models/dist_api.py', '_api_catalog_rows'): 'SEC-R4',
    ('models/dist_api.py', '_api_catalog'): 'SEC-R4',
    ('models/dist_api.py', '_se28_ensure_day'): 'SE-28',
    ('models/dist_api.py', '_api_item_retailer'): 'SE-31',
    ('models/dist_api.py', '_api_item_pre_invoice_cancel'): 'SE-29',
    ('models/dist_login_attempt.py', '_dist_init_secret'): 'SE-21',
    ('models/dist_login_attempt.py', '_dist_key'): 'SE-21',
    ('models/dist_login_attempt.py', '_se21_check'): 'SE-21',
    ('models/dist_login_attempt.py', '_se21_record'): 'SE-21',
    ('models/dist_login_attempt.py', '_dist_purge'): 'SE-21',
    ('models/dist_sync_log.py', '_se26_write'): 'SE-26',
    ('wizards/retailer_reject.py', '_dist_se34_scope'): 'SE-34',             # DEC-115
    ('models/dist_load_template.py', '_dist_se35_default_use'): 'SE-35',  # DEC-119
}


def _sources():
    for base, dirs, files in os.walk(MODULE_DIR):
        dirs[:] = [d for d in dirs if d not in ('tests', '__pycache__')]
        for name in files:
            if name.endswith('.py'):
                path = os.path.join(base, name)
                yield os.path.relpath(path, MODULE_DIR).replace(os.sep, '/'), path


def _po_entries(path):
    """msgid -> msgstr (single-line and multi-line entries)."""
    entries, cur, key = {}, {'msgid': None, 'msgstr': None}, None
    def flush():
        if cur['msgid']:
            entries[cur['msgid']] = cur['msgstr'] or ''
    with open(path, encoding='utf-8') as fh:
        for line in fh:
            line = line.rstrip('\n')
            m = re.match(r'^(msgid|msgstr) "(.*)"$', line)
            if m:
                if m.group(1) == 'msgid':
                    flush()
                    cur = {'msgid': '', 'msgstr': None}
                key = m.group(1)
                cur[key] = (cur[key] or '') + ast.literal_eval('"%s"' % m.group(2))
            elif line.startswith('"') and key:
                cur[key] = (cur[key] or '') + ast.literal_eval(line)
            elif not line.strip():
                key = None
        flush()
    return entries


@tagged('post_install', '-at_install')
class TestStatic(TransactionCase):
    """IG-06, IG-08, NFR-SEC-06, NFR-L10N-01 (Step-1 strings), Part 16 §16.1 layout."""

    def test_sudo_allowlist(self):
        """IG-06 / Part 08 §8.7: sudo() only in the approved system effects, each citing its id;
        no with_user()/SUPERUSER_ID elevation in module code."""
        found = {}
        for rel, path in _sources():
            src = open(path, encoding='utf-8').read()
            tree = ast.parse(src)
            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef):
                    seg = ast.get_source_segment(src, node) or ''
                    for line in seg.splitlines():
                        if '.sudo(' in line and not line.strip().startswith('#'):
                            found[(rel, node.name)] = line
            self.assertNotIn('SUPERUSER_ID', src, rel)
            self.assertNotIn('with_user(', src, rel)
        self.assertEqual(set(found), set(SUDO_ALLOWLIST))
        for key, line in found.items():
            self.assertIn(SUDO_ALLOWLIST[key], line, 'sudo() must cite its §8.7 effect: %s' % (key,))

    def test_view_syntax(self):
        """IG-08: Odoo 17 syntax, no attrs/states attributes."""
        for base, _dirs, files in os.walk(MODULE_DIR):
            for name in files:
                if name.endswith('.xml'):
                    src = open(os.path.join(base, name), encoding='utf-8').read()
                    self.assertNotRegex(src, r'\sattrs=', name)
                    self.assertNotRegex(src, r'\sstates=', name)

    def test_no_raw_sql_writes(self):
        """IG-05: raw SQL only for row locks, the BR-46 partial unique index DDL and the proposed
        DEC-105 lock-counter exception on exactly dist_vehicle, dist_business_day and
        dist_distributor_day (A-14, IG-05)."""
        counters = tuple('UPDATE %s SET dist_lock_seq = dist_lock_seq + 1' % t
                         for t in ('dist_vehicle', 'dist_business_day', 'dist_distributor_day',
                                   'dist_load_template'))   # DEC-120 IG-05 exception
        for rel, path in _sources():
            for line in open(path, encoding='utf-8'):
                if 'cr.execute(' in line:
                    self.assertTrue('FOR UPDATE' in line or 'FOR SHARE' in line or 'CREATE UNIQUE INDEX' in line or 'CREATE OR REPLACE VIEW' in line
                                    or any(c in line for c in counters)
                                    # NFR-REL-02 / SE-21 (DEC-113): a lock-wait setting and an advisory lock, no write
                                    or 'SET LOCAL lock_timeout' in line or 'pg_advisory_xact_lock' in line, rel)
                    self.assertNotIn('%s' % 'UPDATE res_company', line, rel)

    def test_translations_complete(self):
        """FR-UI-02 / NFR-L10N-01: shipped .pot equals the current export; ar.po translates 100 % of it."""
        buf = io.BytesIO()
        trans_export(False, ['dist_van_sales'], buf, 'po', self.env.cr)
        current = buf.getvalue().decode('utf-8')
        tmp = os.path.join(MODULE_DIR, 'i18n', 'dist_van_sales.pot')
        shipped = _po_entries(tmp)
        export_path = '/tmp/dist_van_sales_current.pot'
        with open(export_path, 'w', encoding='utf-8') as fh:
            fh.write(current)
        exported = _po_entries(export_path)
        self.assertEqual(set(shipped), set(exported), 'i18n/dist_van_sales.pot is outdated')
        ar = _po_entries(os.path.join(MODULE_DIR, 'i18n', 'ar.po'))
        missing = sorted(k for k in exported if not ar.get(k))
        self.assertFalse(missing, 'untranslated in ar.po: %s' % missing)

    def test_layout(self):
        """NFR-MNT-04 / Part 16 §16.1: files of Step 1 exist; no empty placeholder folders of later steps."""
        for rel in ('__manifest__.py', 'security/dist_security.xml', 'security/ir.model.access.csv',
                    'data/sequences.xml', 'data/activity_types.xml', 'data/ir_config_parameter.xml',
                    'i18n/dist_van_sales.pot', 'i18n/ar.po', 'README.rst', 'static/description/icon.png',
                    'static/description/index.html', 'doc/user_guide_en.rst', 'doc/user_guide_ar.rst'):
            self.assertTrue(os.path.exists(os.path.join(MODULE_DIR, rel)), rel)
        self.assertTrue(os.path.exists(os.path.join(MODULE_DIR, 'controllers', 'api.py')))   # Step 7 (DEC-113)
        for rel in ('services', 'report'):
            self.assertFalse(os.path.exists(os.path.join(MODULE_DIR, rel)), rel)
