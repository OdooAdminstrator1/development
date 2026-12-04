from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from .common import DistCommon

FIELDS = ('dist_pricelist_id', 'dist_customer_id', 'dist_retailer_creation_mode', 'dist_unsynced_warning_hours',
          'dist_max_open_days', 'dist_sales_tax_id', 'dist_cash_journal_id')


@tagged('post_install', '-at_install')
class TestSettings(DistCommon):
    """SET-G-01 … SET-G-07, X-01, FR-SET-01, FR-SET-04, FR-SET-06, SE-01 (DEC-101 D1)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        syp = env.ref('base.SYP')
        syp.active = True
        eur = env.ref('base.EUR')
        eur.active = True
        cls.currency = syp
        cls.other_currency = eur if cls.c1.currency_id != eur else env.ref('base.GBP')
        cls.other_currency.active = True
        cls.pricelist = env['product.pricelist'].create({'name': 'Distribution SYP', 'currency_id': syp.id, 'company_id': cls.c1.id})
        cls.pricelist_shared = env['product.pricelist'].create({'name': 'Shared PL', 'currency_id': syp.id, 'company_id': False})
        cls.pricelist_c2 = env['product.pricelist'].create({'name': 'C2 PL', 'currency_id': syp.id, 'company_id': cls.c2.id})
        cls.customer = env['res.partner'].create({'name': 'Distribution Customer'})
        Tax = env['account.tax']
        cls.tax_incl = Tax.create({'name': 'Dist 15% incl', 'amount': 15, 'type_tax_use': 'sale',
                                   'price_include': True, 'company_id': cls.c1.id})
        cls.tax_excl = Tax.create({'name': 'Dist 15% excl', 'amount': 15, 'type_tax_use': 'sale',
                                   'price_include': False, 'company_id': cls.c1.id})
        cls.tax_purchase = Tax.create({'name': 'Dist purchase incl', 'amount': 15, 'type_tax_use': 'purchase',
                                       'price_include': True, 'company_id': cls.c1.id})
        cls.c2.country_id = cls.c1.account_fiscal_country_id or cls.c1.country_id or env.ref('base.us')
        group_c2 = env['account.tax.group'].create({'name': 'C2 taxes', 'company_id': cls.c2.id})
        cls.tax_c2 = Tax.create({'name': 'C2 incl', 'amount': 15, 'type_tax_use': 'sale', 'price_include': True,
                                 'company_id': cls.c2.id, 'tax_group_id': group_c2.id})
        Journal = env['account.journal']
        cls.journal = Journal.create({'name': 'Dist Cash', 'type': 'cash', 'code': 'DCSH', 'company_id': cls.c1.id})
        cls.journal_syp = Journal.create({'name': 'Dist Cash SYP', 'type': 'cash', 'code': 'DCSY',
                                          'currency_id': syp.id, 'company_id': cls.c1.id})
        cls.journal_other = Journal.create({'name': 'Dist Cash other', 'type': 'cash', 'code': 'DCOT',
                                            'currency_id': cls.other_currency.id, 'company_id': cls.c1.id})
        cls.journal_bank = Journal.create({'name': 'Dist Bank', 'type': 'bank', 'code': 'DBNK', 'company_id': cls.c1.id})

    # ------------------------------------------------------------------ defaults and validation
    def test_defaults(self):
        """SET-G-03 office_only, SET-G-04 12, SET-G-05 3 on a new company (DEC-099)."""
        company = self.env['res.company'].create({'name': 'Dist defaults'})
        self.assertEqual((company.dist_retailer_creation_mode, company.dist_unsynced_warning_hours,
                          company.dist_max_open_days), ('office_only', 12, 3))

    def test_ranges(self):
        """SET-G-04 1 … 168, SET-G-05 1 … 31."""
        for value in (0, 169, -1):
            with self.assertRaises(ValidationError):
                self.c1.write({'dist_unsynced_warning_hours': value})
        for value in (0, 32):
            with self.assertRaises(ValidationError):
                self.c1.write({'dist_max_open_days': value})
        self.c1.write({'dist_unsynced_warning_hours': 168, 'dist_max_open_days': 31})
        self.c1.write({'dist_unsynced_warning_hours': 1, 'dist_max_open_days': 1})

    def test_tax_validation(self):
        """SET-G-06 / FR-SET-06: price-included sale tax of the same company."""
        with self.assertRaises(ValidationError) as cm:
            self.c1.write({'dist_sales_tax_id': self.tax_excl.id})
        self.assertIn('The distribution tax must be price-included', str(cm.exception))
        with self.assertRaises(ValidationError):
            self.c1.write({'dist_sales_tax_id': self.tax_purchase.id})
        with self.assertRaises(ValidationError):
            self.c1.write({'dist_sales_tax_id': self.tax_c2.id})
        self.c1.write({'dist_sales_tax_id': self.tax_incl.id})

    def test_journal_validation(self):
        """SET-G-07 / FR-SET-06 / ASM-03: cash journal; currency empty or = pricelist currency."""
        self.c1.write({'dist_pricelist_id': self.pricelist.id})
        with self.assertRaises(ValidationError):
            self.c1.write({'dist_cash_journal_id': self.journal_bank.id})
        with self.assertRaises(ValidationError):
            self.c1.write({'dist_cash_journal_id': self.journal_other.id})
        self.c1.write({'dist_cash_journal_id': self.journal.id})
        self.c1.write({'dist_cash_journal_id': self.journal_syp.id})
        # changing the pricelist to another currency re-checks the journal
        pl_other = self.env['product.pricelist'].create({'name': 'Other', 'currency_id': self.other_currency.id})
        with self.assertRaises(ValidationError):
            self.c1.write({'dist_pricelist_id': pl_other.id})

    def test_pricelist_company(self):
        """SET-G-01 / CON-D-06: one company-wide distribution pricelist (same company or shared)."""
        with self.assertRaises(ValidationError):
            self.c1.write({'dist_pricelist_id': self.pricelist_c2.id})
        self.c1.write({'dist_pricelist_id': self.pricelist_shared.id})
        self.c1.write({'dist_pricelist_id': self.pricelist.id})

    # ------------------------------------------------------------------ FR-SET-04
    def test_missing_settings_listed_together(self):
        """FR-SET-04: one error naming every missing setting."""
        self.c1.write({'dist_pricelist_id': False, 'dist_customer_id': False, 'dist_sales_tax_id': False})
        with self.assertRaises(UserError) as cm:
            self.c1._dist_check_settings(['dist_customer_id', 'dist_pricelist_id', 'dist_sales_tax_id'])
        msg = str(cm.exception)
        self.assertTrue(msg.startswith('Missing setting: '), msg)
        for label in ('Distribution pricelist', 'Distribution Customer', 'Distribution sales tax (price included)'):
            self.assertIn(label, msg)
        self.c1.write({'dist_customer_id': self.customer.id})
        with self.assertRaises(UserError) as cm:
            self.c1._dist_check_settings(['dist_customer_id', 'dist_pricelist_id', 'dist_sales_tax_id'])
        self.assertTrue(str(cm.exception).startswith('Missing setting: Distribution pricelist, Distribution sales tax'))
        self.c1.write({'dist_pricelist_id': self.pricelist.id, 'dist_sales_tax_id': self.tax_incl.id})
        self.assertTrue(self.c1._dist_check_settings(['dist_customer_id', 'dist_pricelist_id', 'dist_sales_tax_id']))

    def test_missing_settings_arabic(self):
        """FR-SET-04 + NFR-L10N-01: message and labels in Arabic."""
        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module']._load_module_terms(['dist_van_sales'], ['ar_001'], overwrite=True)
        self.c1.write({'dist_customer_id': False})
        with self.assertRaises(UserError) as cm:
            self.c1.with_context(lang='ar_001')._dist_check_settings(['dist_customer_id'])
        msg = str(cm.exception)
        self.assertIn('زبون التوزيع', msg)
        self.assertNotIn('Missing setting', msg)

    # ------------------------------------------------------------------ FR-SET-01 / SE-01
    def _wizard(self, user, **vals):
        return self.env['dist.settings.wizard'].with_user(user).create(vals)

    def test_admin_screen_saves_seven_fields(self):
        """FR-SET-01: ADM without Settings/Access-Rights admin opens and saves the screen."""
        for g in ('base.group_system', 'base.group_erp_manager', 'stock.group_stock_manager'):
            self.assertFalse(self.adm.has_group(g), g)
        wiz = self._wizard(self.adm)
        self.assertEqual(wiz.company_id, self.c1)
        self.assertEqual(wiz.dist_max_open_days, self.c1.dist_max_open_days)
        wiz.write({'dist_pricelist_id': self.pricelist.id, 'dist_customer_id': self.customer.id,
                   'dist_retailer_creation_mode': 'office_and_app', 'dist_unsynced_warning_hours': 24,
                   'dist_max_open_days': 5, 'dist_sales_tax_id': self.tax_incl.id,
                   'dist_cash_journal_id': self.journal_syp.id})
        before = self.c1.read([f for f in self.c1._fields if f not in FIELDS and self.c1._fields[f].store
                               and f not in ('write_date', 'write_uid', '__last_update')])[0]
        wiz.action_save()
        self.assertEqual(self.c1.dist_pricelist_id, self.pricelist)
        self.assertEqual(self.c1.dist_customer_id, self.customer)
        self.assertEqual(self.c1.dist_retailer_creation_mode, 'office_and_app')
        self.assertEqual((self.c1.dist_unsynced_warning_hours, self.c1.dist_max_open_days), (24, 5))
        self.assertEqual(self.c1.dist_sales_tax_id, self.tax_incl)
        self.assertEqual(self.c1.dist_cash_journal_id, self.journal_syp)
        self.c1.invalidate_recordset()
        after = self.c1.read(list(before))[0]
        self.assertEqual(before, after, 'SE-01 writes the seven X-01 fields only')
        # reopening shows the saved values
        self.assertEqual(self._wizard(self.adm).dist_max_open_days, 5)

    def test_admin_screen_validates(self):
        """FR-SET-06 through the ADM screen: invalid values are rejected, nothing saved."""
        self.c1.write({'dist_sales_tax_id': self.tax_incl.id})
        wiz = self._wizard(self.adm, dist_sales_tax_id=self.tax_excl.id)
        # assertRaises (unlike assertRaisesRegex) runs inside a savepoint in Odoo 17, like the
        # transaction rollback the RPC layer performs on the error.
        with self.assertRaises(ValidationError) as cm:
            wiz.action_save()
        self.assertIn('The distribution tax must be price-included', str(cm.exception))
        self.env.invalidate_all()
        self.assertEqual(self.c1.dist_sales_tax_id, self.tax_incl)

    def test_non_admin_refused(self):
        """FR-SET-01 AC: SUP (and other roles) get AccessError on the screen and by RPC."""
        for user in (self.sup, self.whk, self.acc, self.aud, self.erp_mgr, self.sales):
            with self.assertRaises(AccessError, msg=user.login):
                self._wizard(user)
        wiz = self.env['dist.settings.wizard'].with_user(self.adm).create({'dist_max_open_days': 7})
        with self.assertRaises(AccessError):
            wiz.with_user(self.sup).action_save()
        self.env.invalidate_all()
        self.assertNotEqual(self.c1.dist_max_open_days, 7)

    def test_foreign_company_refused(self):
        """SE-01 checks: the screen's company must be the caller's current company."""
        wiz = self._wizard(self.adm_c1c2)
        wiz.sudo().company_id = self.c2
        with self.assertRaises(AccessError):
            wiz.action_save()
        wiz = self.env['dist.settings.wizard'].with_user(self.adm_c1c2).with_company(self.c2).create({'dist_max_open_days': 9})
        wiz.action_save()
        self.assertEqual(self.c2.dist_max_open_days, 9)
        self.assertNotEqual(self.c1.dist_max_open_days, 9)

    def test_crafted_input_cannot_reach_other_fields(self):
        """SE-01: no other company field can be written through the screen; direct company write
        by ADM stays forbidden by standard rights."""
        with self.assertRaises(ValueError):
            self._wizard(self.adm, phone='123')
        with self.assertRaises(AccessError):
            self.c1.with_user(self.adm).write({'dist_max_open_days': 4})

    def test_unreadable_reference_refused(self):
        """SE-01: referenced records must be readable by the caller (no blind ids)."""
        wiz = self._wizard(self.adm)
        wiz.sudo().dist_pricelist_id = self.pricelist_c2  # record of another company
        with self.assertRaises(AccessError):
            wiz.action_save()

    def test_settings_admin_standard_page(self):
        """FR-SET-01: Settings administrators keep the Distribution section of Settings; ADM
        cannot use res.config.settings."""
        arch = self.env['res.config.settings'].with_user(self.sysadmin).get_view()['arch']
        self.assertIn('name="dist_van_sales"', arch)
        settings = self.env['res.config.settings'].with_user(self.sysadmin).create({'dist_max_open_days': 6})
        settings.execute()
        self.assertEqual(self.c1.dist_max_open_days, 6)
        with self.assertRaises(AccessError):
            self.env['res.config.settings'].with_user(self.adm).create({'dist_max_open_days': 8})
