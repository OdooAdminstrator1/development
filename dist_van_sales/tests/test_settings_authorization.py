from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from .common import DistCommon, SUP


@tagged('post_install', '-at_install')
class TestSettingsAuthorization(DistCommon):
    """RV-S1-01 (supervisor review 09): SET-G-01 … SET-G-07 (X-01) are protected at the
    res.company boundary (FR-SET-01, DEC-101 D1). Only ADM, Settings administrators and the
    SE-01 elevated save may set them; every other ORM/RPC path is refused, while ordinary
    company operations and default initialization keep working."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.company_admin = new_test_user(env, login='dist_company_admin', groups=','.join([
            'base.group_erp_manager', 'sales_team.group_sale_manager', 'stock.group_stock_manager',
            'account.group_account_manager']))
        cls.sup_um = new_test_user(env, login='dist_sup_um', groups=SUP + ',base.group_erp_manager')
        cls.pricelist = env['product.pricelist'].create({'name': 'Auth PL', 'company_id': cls.c1.id})
        cls.partner = env['res.partner'].create({'name': 'Auth customer'})
        cls.values = {
            'dist_pricelist_id': cls.pricelist.id, 'dist_customer_id': cls.partner.id,
            'dist_retailer_creation_mode': 'office_and_app', 'dist_unsynced_warning_hours': 20,
            'dist_max_open_days': 7,
        }

    def test_access_rights_only_cannot_write(self):
        """Reproduction of RV-S1-01: Access Rights without ADM/Settings admin is refused."""
        for name, value in self.values.items():
            with self.assertRaises(AccessError, msg=name):
                self.c1.with_user(self.erp_mgr).write({name: value})
        self.env.invalidate_all()
        self.assertEqual(self.c1.dist_max_open_days, 3)

    def test_other_company_authorized_non_adm_refused(self):
        """Users with full standard company rights, or a non-ADM distribution role plus Access
        Rights, cannot set distribution settings."""
        for user in (self.company_admin, self.sup_um):
            with self.assertRaises(AccessError, msg=user.login):
                self.c1.with_user(user).write({'dist_max_open_days': 7})

    def test_context_cannot_bypass(self):
        """No client-controlled context key unlocks the protection."""
        for ctx in ({'dist_settings_allowed': True}, {'install_mode': True}, {'dist_initialize': True}):
            with self.assertRaises(AccessError, msg=str(ctx)):
                self.c1.with_user(self.erp_mgr).with_context(**ctx).write({'dist_max_open_days': 7})

    def test_create_with_explicit_values_refused(self):
        """Explicit non-default protected values on company creation are refused for non-ADM."""
        with self.assertRaises(AccessError):
            self.env['res.company'].with_user(self.company_admin).create({'name': 'Auth C9', 'dist_max_open_days': 9})

    def test_ordinary_company_operations_kept(self):
        """Ordinary creation (defaults applied), unrelated writes and unchanged values still work."""
        # company_admin: Access Rights + Sales/Inventory/Accounting managers (company creation
        # also creates the company's partner, which Access Rights alone may not do)
        company = self.env['res.company'].with_user(self.company_admin).create({'name': 'Auth plain company'})
        self.assertEqual((company.dist_retailer_creation_mode, company.dist_unsynced_warning_hours,
                          company.dist_max_open_days), ('office_only', 12, 3))
        self.c1.with_user(self.erp_mgr).write({'report_footer': 'Footer'})  # stored company field (name/phone also write the partner)
        self.c1.with_user(self.erp_mgr).write({'dist_max_open_days': self.c1.dist_max_open_days})
        company.with_user(self.company_admin).write({'dist_retailer_creation_mode': 'office_only'})

    def test_authorized_paths(self):
        """ADM wizard (SE-01), a Settings administrator directly and via Settings, ADM with the
        standard company rights directly: allowed; validations still apply."""
        wiz = self.env['dist.settings.wizard'].with_user(self.adm).create({'dist_max_open_days': 4})
        wiz.action_save()
        self.assertEqual(self.c1.dist_max_open_days, 4)
        self.c1.with_user(self.sysadmin).write({'dist_max_open_days': 5})
        self.assertEqual(self.c1.dist_max_open_days, 5)
        settings = self.env['res.config.settings'].with_user(self.sysadmin).create({'dist_max_open_days': 6})
        settings.execute()
        self.assertEqual(self.c1.dist_max_open_days, 6)
        self.c1.with_user(self.adm_um).write({'dist_max_open_days': 8})
        self.assertEqual(self.c1.dist_max_open_days, 8)
        with self.assertRaises(ValidationError):
            self.c1.with_user(self.sysadmin).write({'dist_max_open_days': 40})
