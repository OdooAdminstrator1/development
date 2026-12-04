"""Step 9 UI review as permanent checks: FR-UI-01 (header buttons restricted by group and state), FR-UI-03 (money
fields carry a currency), FR-UI-04 / NFR-AUD-01 (documents and master data use the chatter with tracked state),
NFR-AUD-02 (transactional records are not deleted)."""
from lxml import etree

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from .test_step4 import Step4Common

DOCUMENTS = ['dist.retailer', 'dist.distributor', 'dist.vehicle', 'dist.device', 'dist.business.day',
             'dist.distributor.day', 'dist.pre.invoice', 'dist.collection']   # M-02, M-03, M-04, M-08, M-12, M-13, M-15, M-17


@tagged('post_install', '-at_install')
class TestUiReview(TransactionCase):

    def _module_views(self):
        data = self.env['ir.model.data'].search([('module', '=', 'dist_van_sales'), ('model', '=', 'ir.ui.view')])
        return self.env['ir.ui.view'].browse(data.mapped('res_id'))

    def test_fr_ui_01_header_buttons(self):
        """NFR-USE-01 / FR-UI-01: every button placed in a form header by this module states its groups and the states where
        it shows (standard statusbar header)."""
        missing = []
        for view in self._module_views().filtered(lambda v: v.type == 'form'):
            arch = etree.fromstring(view.arch_db.encode())
            for button in arch.xpath('//header//button | //xpath[@expr="//header/field[@name=\'state\']"]//button'):
                if button.get('special'):
                    continue
                if not button.get('groups') or not button.get('invisible'):
                    missing.append((view.name, button.get('name')))
        self.assertFalse(missing, 'header buttons without groups or state condition: %s' % missing)

    def test_fr_ui_03_money_fields_have_a_currency(self):
        """NFR-L10N-03: Every Monetary field of the module's models names an existing currency field."""
        problems = []
        for name in self.env.registry.models:
            model = self.env[name]
            for fname, field in model._fields.items():
                if field.type == 'monetary' and getattr(field, '_module', None) == 'dist_van_sales':
                    if field.get_currency_field(model) not in model._fields:
                        problems.append((name, fname))
        self.assertFalse(problems)

    def test_fr_ui_04_chatter_and_tracking(self):
        """Documents and master data inherit the chatter; their state or approval field is tracked."""
        for name in DOCUMENTS:
            model = self.env[name]
            self.assertIn('message_ids', model._fields, name)
            self.assertIn('activity_ids', model._fields, name)
            state = model._fields.get('state') or model._fields.get('approval_state') or model._fields.get('account_state') \
                or model._fields.get('active')
            self.assertTrue(state and (state.tracking or state.name == 'active'), name)



@tagged('post_install', '-at_install')
class TestNoDeletion(Step4Common):

    def test_nfr_aud_02_no_deletion(self):
        """NFR-AUD-02: Business Days, pre-invoices, collections and retailers cannot be deleted (cancel or archive
        instead), not even by a Distribution Admin."""
        inv = self._sale(1)
        col = self._collect(inv, self.price_a / 2)
        for record in (self.bd, inv, col, self.rt1):
            with self.assertRaises(UserError, msg=record._name), self.env.cr.savepoint():
                record.with_user(self.adm).unlink()


@tagged('post_install', '-at_install')
class TestIndexes(TransactionCase):

    def test_nfr_per_04_indexes(self):
        """NFR-PER-04: on the module's stored models, the rule and filter fields warehouse_id, business_day_id,
        distributor_id, state, client_uuid and retailer_id are indexed wherever they are stored."""
        names = ('warehouse_id', 'business_day_id', 'distributor_id', 'state', 'client_uuid', 'retailer_id')
        missing = []
        for model_name in self.env.registry.models:
            model = self.env[model_name]
            if not model_name.startswith('dist.') or model._abstract or model._transient or not model._auto:
                continue
            for fname in names:
                field = model._fields.get(fname)
                unique = any(definition.replace(' ', '') == 'unique(%s)' % fname for _n, definition, _m in model._sql_constraints)
                if field and field.store and not field.index and not unique:      # a unique constraint is an index
                    missing.append('%s.%s' % (model_name, fname))
        self.assertFalse(missing, 'not indexed: %s' % ', '.join(sorted(missing)))
