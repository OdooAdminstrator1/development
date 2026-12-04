from odoo.exceptions import ValidationError
from odoo.tests import tagged

from .common import DistMasterCommon


@tagged('post_install', '-at_install')
class TestTemplateCorrections(DistMasterCommon):
    """Review 13 item 1 (FR-TPL-03, SDD-05) and item 2 (M-06 at least one line)."""

    def _packaged_line(self):
        return self.tpl1.line_ids.filtered(lambda l: l.product_id == self.prod_b)  # 2 cartons of 24 = 48

    def test_quantity_only_edit_on_packaged_line(self):
        """FR-TPL-03: a direct quantity edit on a packaged line cannot store a base quantity that
        disagrees with packaging count × content."""
        line = self._packaged_line()
        with self.assertRaises(ValidationError):
            line.with_user(self.adm).write({'quantity': 50})
        self.env.invalidate_all()
        self.assertEqual(line.quantity, 48)
        line.with_user(self.adm).write({'quantity': 72, 'packaging_qty': 3})  # consistent edit
        self.assertEqual(line.quantity, 72)

    def test_packaging_change_recomputes(self):
        """FR-TPL-03: changing the packaging recomputes the base quantity."""
        line = self._packaged_line()
        six = self.env['product.packaging'].create({'name': 'Six-pack', 'product_id': self.prod_b.id, 'qty': 6})
        line.with_user(self.adm).write({'packaging_id': six.id})
        self.assertEqual(line.quantity, 12)

    def test_unpackaged_base_entry_kept(self):
        """Base-unit entry stays available for lines without packaging (and after removing it)."""
        line = self.tpl1.line_ids.filtered(lambda l: l.product_id == self.prod_a)
        line.with_user(self.adm).write({'quantity': 7})
        self.assertEqual(line.quantity, 7)
        packaged = self._packaged_line()
        packaged.with_user(self.adm).write({'packaging_id': False, 'packaging_qty': 0, 'quantity': 30})
        self.assertEqual(packaged.quantity, 30)

    def test_defaults_and_import_use_effective_values(self):
        """Create normalizes the effective packaging inputs, including context defaults and import."""
        tpl = self.tpl2
        line = self.env['dist.load.template.line'].with_user(self.adm).with_context(
            default_packaging_id=self.carton.id, default_packaging_qty=1).create(
            {'template_id': tpl.id, 'product_id': self.prod_b.id, 'quantity': 5})
        self.assertEqual(line.quantity, 24)
        target = self.env['dist.load.template'].with_user(self.adm).create(
            {'name': 'Import target', 'line_ids': [(0, 0, {'product_id': self.prod_a.id, 'quantity': 1})]})
        res = self.env['dist.load.template.line'].with_user(self.adm).load(
            ['template_id/.id', 'product_id/.id', 'packaging_id/.id', 'packaging_qty', 'quantity'],
            [[str(target.id), str(self.prod_b.id), str(self.carton.id), '2', '1']])
        self.assertFalse(res['messages'], res['messages'])
        self.assertEqual(self.env['dist.load.template.line'].browse(res['ids']).quantity, 48)

    def test_moving_last_line_refused(self):
        """M-06: moving a template's only line to another template is refused; both templates keep
        their lines (same transaction)."""
        only = self.tpl2.line_ids
        self.assertEqual(len(only), 1)
        with self.assertRaises(ValidationError):
            only.with_user(self.adm).write({'template_id': self.tpl_extra.id})
        self.env.invalidate_all()
        self.assertEqual(only.template_id, self.tpl2)
        # moving one of several lines is allowed when the destination has no line for that product
        line_a = self.tpl1.line_ids.filtered(lambda l: l.product_id == self.prod_a)
        line_a.with_user(self.adm).write({'template_id': self.tpl_extra.id})
        self.assertIn(line_a, self.tpl_extra.line_ids)
        self.assertTrue(self.tpl1.line_ids)

    def test_moving_to_other_company_refused(self):
        line_b = self._packaged_line()  # tpl_c2 has no line for prod_b (avoids the unique constraint)
        with self.assertRaises(ValidationError):
            line_b.write({'template_id': self.tpl_c2.id})

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.tpl_extra = cls.env['dist.load.template'].create({'name': 'Extra', 'line_ids': [
            (0, 0, {'product_id': cls.prod_b.id, 'quantity': 3})]})
