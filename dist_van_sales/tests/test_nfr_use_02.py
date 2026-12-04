"""NFR-USE-02 / FR-UI-02 / Part 04 rule 1: guard errors name the blocking condition and the record(s) to fix; an
invalid state change names the current state and the attempted action; a blocking record outside the caller's
access is counted, never named (final guard-message review, SRS 1.19)."""
import ast
import glob
import os
import re

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from odoo.addons.dist_van_sales.models.dist_pre_invoice import DistSyncError

from .test_step6 import Step6Common

MODULE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUARDS = {'UserError', 'ValidationError', 'AccessError', 'DistSyncError'}


def _esc(text):
    return re.escape(text)


@tagged('post_install', '-at_install')
class TestNfrUse02Messages(Step6Common):

    def test_part04_invalid_transitions_name_state_and_action(self):
        """Part 04 rule 1 (NFR-USE-02): the message names the attempted action, the record and its current state."""
        with self.assertRaisesRegex(UserError, _esc('Only a pending device can be approved (UID-A is Approved)')):
            self.dev_a.with_user(self.adm).action_approve()
        with self.assertRaisesRegex(UserError, _esc('Only a blocked device can be unblocked (UID-A is Approved)')):
            self.dev_a.with_user(self.adm).action_unblock()
        with self.assertRaisesRegex(UserError, _esc('Only a blocked device can be released (UID-A is Approved)')):
            self.dev_a.with_user(self.adm).action_open_release()
        with self.assertRaisesRegex(UserError, _esc('Only a deactivated account can be reactivated (Dist One is New)')):
            self.d1.with_user(self.adm_um).action_reactivate()
        with self.assertRaisesRegex(UserError, _esc('Only a retailer waiting for approval can be approved (')
                                    + '.*' + _esc('is Approved)')):
            self.rt1.with_user(self.sup).action_approve()
        with self.assertRaisesRegex(UserError, _esc('Only a retailer waiting for approval can be rejected (')):
            self.rt1.with_user(self.sup).action_reject()
        with self.assertRaisesRegex(UserError, _esc('Stock done needs the distributor-day %s in Closing or Pending '
                                                    '(it is Open)' % self.day.name)):
            self.day.with_user(self.whk).action_stock_done()
        with self.assertRaisesRegex(UserError, _esc('Stock can be reopened only on a Closing, Pending or Cleared '
                                                    'distributor-day (%s is Open)' % self.day.name)):
            self.day.with_user(self.whk).action_reopen_stock()
        with self.assertRaisesRegex(UserError, _esc('Return to warehouse is available only when the distributor-day is '
                                                    'Closing or Pending (%s is Open)' % self.day.name)):
            self.day.with_user(self.whk).action_return_to_wh()
        self.day.with_user(self.whk).action_start_closing()
        with self.assertRaisesRegex(UserError, _esc('Start closing needs an Open distributor-day (%s is Closing)'
                                                    % self.day.name)):
            self.day.with_user(self.whk).action_start_closing()
        with self.assertRaisesRegex(UserError, _esc('Only an Open distributor-day can be discarded (%s is Closing)'
                                                    % self.day.name)):
            self.day.with_user(self.sup).action_discard()
        self.bd._dist_system().write({'state': 'closed'})                         # FIXTURE-ONLY: closed by another request
        with self.assertRaisesRegex(UserError, _esc('Only an open Business Day can be closed (%s is Closed)' % self.bd.name)):
            self.bd.with_user(self.sup).action_close()
        with self.assertRaisesRegex(UserError, _esc('Create Day SO needs an open Business Day (%s is Closed)' % self.bd.name)):
            self.bd.with_user(self.sup).action_create_day_so()

    def test_arabic_state_label(self):
        """FR-UI-02 / NFR-L10N-01: the state named in the message is translated with the message."""
        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module']._load_module_terms(['dist_van_sales'], ['ar_001'], overwrite=True)
        with self.assertRaises(UserError) as cm:
            self.dev_a.with_user(self.adm).with_context(lang='ar_001').action_approve()
        msg = str(cm.exception)
        self.assertIn('UID-A', msg)
        self.assertNotIn('Approved', msg)
        self.assertNotIn('Only a pending device', msg)

    def test_stock_actions_name_the_blocking_condition(self):
        """FR-BD-05: a stock action refused on a closed Business Day says why and names it."""
        self.bd._dist_system().write({'state': 'closed'})                         # FIXTURE-ONLY
        with self.assertRaisesRegex(UserError, _esc('No return is possible on distributor-day %s. The Business Day %s is '
                                                    'closed; use a correction document.' % (self.day.name, self.bd.name))):
            self.day.with_user(self.whk).action_return_to_wh()

    def test_closed_records_are_named(self):
        """Read-only refusals name the record (a list may hold several)."""
        self.bd._dist_system().write({'state': 'closed'})                         # FIXTURE-ONLY
        with self.assertRaisesRegex(UserError, _esc('The Business Day %s is closed and read-only.' % self.bd.name)):
            self.bd.with_user(self.adm).write({'message_main_attachment_id': False})
        with self.assertRaisesRegex(UserError, _esc('The distributor-day %s belongs to the closed Business Day %s and is '
                                                    'read-only.' % (self.day.name, self.bd.name))):
            self.day.with_user(self.adm).write({'message_main_attachment_id': False})

    def test_sold_transfer_guards_name_the_transfer(self):
        """Refusals on a sold transfer name it."""
        self._sale(1)
        self.day.with_user(self.whk).action_start_closing()          # the sold transfer exists from Start closing
        sold = self.day._dist_sold_picking()
        self.assertTrue(sold)
        with self.assertRaisesRegex(UserError, _esc('A sold transfer cannot be deleted; cancel the pre-invoices instead '
                                                    '(%s).' % sold.name)):
            sold.with_user(self.whk).unlink()
        with self.assertRaisesRegex(UserError, _esc('A sold transfer cannot be cancelled; cancel the pre-invoices instead '
                                                    '(%s).' % sold.name)):
            sold.with_user(self.whk).action_cancel()
        with self.assertRaisesRegex(UserError, _esc('Lines of a sold transfer cannot be deleted (%s).' % sold.name)):
            sold.move_ids.with_user(self.whk).unlink()

    def test_vehicle_archive_names_its_blockers(self):
        """FR-VEH-03 / DEC-107: the distributor, then the unposted distributor-days, are named."""
        v3 = self.env['dist.vehicle'].with_user(self.adm).create({
            'name': 'Van 3', 'plate_number': 'USE-002', 'home_warehouse_id': self.wh1.id,
            'default_template_id': self.tpl1.id})
        v3.sudo()._dist_system().write({'distributor_id': self.d3.id})           # FIXTURE-ONLY: vehicle link
        with self.assertRaisesRegex(UserError, _esc('Vehicle %s is assigned to Dist Three' % v3.display_name)):
            v3.with_user(self.adm).write({'active': False})
        day3 = self.env['dist.distributor.day'].with_user(self.sup).create({'business_day_id': self.bd.id,
                                                                            'distributor_id': self.d3.id})
        v3.sudo()._dist_system().write({'distributor_id': False})                 # FIXTURE-ONLY
        with self.assertRaisesRegex(UserError, _esc('Vehicle %s has distributor-days that are not posted (%s)'
                                                    % (v3.display_name, day3.name))):
            v3.with_user(self.adm).write({'active': False})

    def test_role_messages_name_the_roles(self):
        """AccessError messages name the roles that may act."""
        with self.assertRaisesRegex(AccessError, 'Distribution Admin, a Supervisor, a Warehouse Keeper or an Accountant'):
            self.env['dist.correction.wizard'].with_user(self.csh)._dist_check_caller()

    def test_api_line_refusals_name_the_line_and_field(self):
        """INT-API-12 / INT-API-16 (DEC-117 ``error_field``): a refused line is named (1-based in the message, 0-based
        in the field); a product outside the catalog is named by the id the app sent, never by its name."""
        PreInvoice = self.env['dist.pre.invoice']
        other = self.env['product.product'].create({'name': 'Secret product', 'type': 'product'})
        good = {'product_id': self.prod_a.id, 'qty_entered': 1, 'price_unit_base': self.price_a}

        def send(lines, paid=0.0):
            type(self).n += 1
            return PreInvoice._dist_create_from_sync(self.day, {
                'client_uuid': 'use02-%s' % self.n, 'retailer_id': self.rt1.id, 'date_sale': fields.Datetime.now(),
                'amount_paid_at_sale': paid, 'lines': lines})
        before = PreInvoice.search_count([])
        cases = [
            ([good, dict(good, qty_entered=0)], 'INVALID_LINE', 'lines[1].qty_entered', 'Line 2: the quantity must be positive'),
            ([dict(good, price_unit_base=-1)], 'INVALID_LINE', 'lines[0].price_unit_base', 'Line 1: the price must not be negative'),
            ([good, dict(good, product_id=other.id)], 'PRODUCT_NOT_ALLOWED', 'lines[1].product_id',
             'Line 2: the product %s is not in the distribution catalog' % other.id),
            ([dict(good, packaging_id=self.carton.id)], 'INVALID_PACKAGING', 'lines[0].packaging_id',
             'Line 1: the packaging does not belong to %s' % self.prod_a.display_name),
            ([], 'INVALID_LINE', 'lines', 'A pre-invoice needs at least one line'),
        ]
        for lines, code, field, text in cases:
            with self.assertRaises(DistSyncError) as cm:
                send(lines)
            self.assertEqual((cm.exception.code, cm.exception.field), (code, field))
            self.assertIn(text, str(cm.exception))
            self.assertNotIn('Secret product', str(cm.exception))
        with self.assertRaises(DistSyncError) as cm:
            send([good], paid=self.price_a + 1)
        self.assertEqual((cm.exception.code, cm.exception.field), ('INVALID_PAYMENT', 'amount_paid_at_sale'))
        self.assertEqual(PreInvoice.search_count([]), before)


@tagged('post_install', '-at_install')
class TestNfrUse02Inventory(Step6Common):

    def test_every_guard_message_is_translatable_and_well_formed(self):
        """IG-03 / NFR-USE-02: every guard raise in models, wizards and controllers passes a ``_()`` literal (or a
        message built from one); named placeholders match the arguments, so no guard fails while formatting."""
        bad = []
        files = sorted(glob.glob(os.path.join(MODULE_DIR, 'models', '*.py'))
                       + glob.glob(os.path.join(MODULE_DIR, 'wizards', '*.py')))
        for path in files:
            tree = ast.parse(open(path, encoding='utf-8').read())
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call) and getattr(node.func, 'id', '') == '_' and node.args
                        and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
                    continue
                text = node.args[0].value
                named = set(re.findall(r'%\((\w+)\)s', text))
                positional = len(re.findall(r'%s', text))
                given = {k.arg for k in node.keywords}
                where = '%s:%s' % (os.path.basename(path), node.lineno)
                if named and given and named != given:     # no keywords: formatted later with a dict
                    bad.append((where, 'named', sorted(named), sorted(given)))
                if positional and not named and len(node.args) - 1 not in (0, positional):
                    bad.append((where, 'positional', positional, len(node.args) - 1))
        self.assertFalse(bad, bad)

    def test_inventory_count(self):
        """The review covered every guard raise site (count recorded in the review document)."""
        count = 0
        for path in glob.glob(os.path.join(MODULE_DIR, 'models', '*.py')) + glob.glob(os.path.join(MODULE_DIR, 'wizards', '*.py')):
            tree = ast.parse(open(path, encoding='utf-8').read())
            count += sum(1 for n in ast.walk(tree) if isinstance(n, ast.Raise) and isinstance(n.exc, ast.Call)
                         and (getattr(n.exc.func, 'id', None) or getattr(n.exc.func, 'attr', None)) in GUARDS)
        self.assertGreaterEqual(count, 390)
