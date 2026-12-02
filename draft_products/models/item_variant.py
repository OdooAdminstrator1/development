# -*- coding: utf-8 -*-
from odoo import api, fields, models, tools, _
from odoo.exceptions import UserError, ValidationError


class ItemVariant(models.Model):
    """Equivalent of ``product.product``.

    Delegation inheritance (``_inherits``) on ``x_item.template``: each variant
    owns a mandatory ``template_id`` and transparently exposes all template
    fields (name, uom_id, list_price, ...). Creating a variant without a
    template creates the template on the fly; deleting the template cascades
    to its variants.
    """
    _name = 'x_item.variant'
    _description = "Item Variant"
    _inherits = {'x_item.template': 'template_id'}
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'priority desc, default_code, name, id'
    _rec_names_search = ['name', 'default_code', 'template_id.default_code', 'barcode']
    _check_company_domain = models.check_company_domain_parent_of

    template_id = fields.Many2one(
        'x_item.template', string="Item Template",
        auto_join=True, index=True, ondelete='cascade', required=True)
    active = fields.Boolean(
        "Active", default=True,
        help="If unchecked, it will allow you to hide the variant without removing it.")

    default_code = fields.Char(
        "Internal Reference", index=True,
        help="Variant reference (SKU). When empty, the template reference is used.")
    code = fields.Char("Reference", compute='_compute_code')
    barcode = fields.Char(
        "Barcode", copy=False, index='btree_not_null',
        help="International Article Number used for item identification.")

    product_template_attribute_value_ids = fields.Many2many(
        'x_item.template.attribute.value',
        relation='x_item_variant_combination',
        column1='variant_id',
        column2='ptav_id',
        string="Attribute Values",
        ondelete='restrict')
    # Same relation, restricted to values that actually differentiate variants
    # (values of single-value lines are hidden): used for display.
    product_template_variant_value_ids = fields.Many2many(
        'x_item.template.attribute.value',
        relation='x_item_variant_combination',
        column1='variant_id',
        column2='ptav_id',
        domain=[('attribute_line_id.value_count', '>', 1)],
        string="Variant Values",
        ondelete='restrict')
    # Canonical key of the combination, protected by a partial unique index
    # (see `init`): at most one *active* variant per combination and template.
    combination_indices = fields.Char(compute='_compute_combination_indices', store=True, index=True)

    price_extra = fields.Float(
        "Variant Price Extra", compute='_compute_price_extra', digits='Item Price',
        help="Sum of the extra prices of the variant attribute values.")
    lst_price = fields.Float(
        "Sales Price", compute='_compute_lst_price', inverse='_set_lst_price', digits='Item Price',
        help="Template sales price + extra price of the variant attribute values.")
    standard_price = fields.Float(
        "Cost", company_dependent=True, digits='Item Price',
        help="Cost of the variant (per company).")

    # Variant own images (technical) ...
    image_variant_1920 = fields.Image("Variant Image", max_width=1920, max_height=1920)
    image_variant_1024 = fields.Image("Variant Image 1024", related='image_variant_1920',
                                      max_width=1024, max_height=1024, store=True)
    image_variant_512 = fields.Image("Variant Image 512", related='image_variant_1920',
                                     max_width=512, max_height=512, store=True)
    image_variant_256 = fields.Image("Variant Image 256", related='image_variant_1920',
                                     max_width=256, max_height=256, store=True)
    image_variant_128 = fields.Image("Variant Image 128", related='image_variant_1920',
                                     max_width=128, max_height=128, store=True)
    # ... and the user-facing images, falling back on the template image.
    image_1920 = fields.Image("Image", compute='_compute_image_1920', inverse='_set_image_1920')
    image_1024 = fields.Image("Image 1024", compute='_compute_image_1024')
    image_512 = fields.Image("Image 512", compute='_compute_image_512')
    image_256 = fields.Image("Image 256", compute='_compute_image_256')
    image_128 = fields.Image("Image 128", compute='_compute_image_128')
    # Bump the variant write_date when the template changes so that cached
    # image URLs (which embed write_date) are refreshed (same trick as core).
    write_date = fields.Datetime(compute='_compute_write_date', store=True)

    # Bills of materials helpers
    variant_bom_ids = fields.One2many('x_item.bom', 'product_id', string="Variant BoMs")
    bom_line_ids = fields.One2many('x_item.bom.line', 'product_id', string="BoM Components")
    bom_count = fields.Integer("# Bills of Materials", compute='_compute_bom_count')
    used_in_bom_count = fields.Integer("# BoM Where Used", compute='_compute_used_in_bom_count')

    def init(self):
        """At most one active variant per combination (same as core)."""
        self.env.cr.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS x_item_variant_combination_unique"
            " ON %s (template_id, combination_indices) WHERE active IS TRUE" % self._table)

    # -------------------------------------------------------------------------
    # Compute / inverse
    # -------------------------------------------------------------------------

    @api.depends('default_code', 'template_id.default_code')
    def _compute_code(self):
        for variant in self:
            variant.code = variant.default_code or variant.template_id.default_code

    @api.depends('product_template_attribute_value_ids')
    def _compute_combination_indices(self):
        for variant in self:
            variant.combination_indices = variant.product_template_attribute_value_ids._ids2str()

    @api.depends('product_template_attribute_value_ids.price_extra')
    def _compute_price_extra(self):
        for variant in self:
            variant.price_extra = sum(variant.product_template_attribute_value_ids.mapped('price_extra'))

    @api.depends('list_price', 'price_extra')
    @api.depends_context('uom')
    def _compute_lst_price(self):
        to_uom = self.env['uom.uom'].browse(self.env.context['uom']) if self.env.context.get('uom') else None
        for variant in self:
            list_price = variant.uom_id._compute_price(variant.list_price, to_uom) if to_uom else variant.list_price
            variant.lst_price = list_price + variant.price_extra

    def _set_lst_price(self):
        """Setting the variant price updates the (shared) template base price."""
        for variant in self:
            if self.env.context.get('uom'):
                value = self.env['uom.uom'].browse(self.env.context['uom'])._compute_price(
                    variant.lst_price, variant.uom_id)
            else:
                value = variant.lst_price
            variant.write({'list_price': value - variant.price_extra})

    def _compute_image_1920(self):
        for variant in self:
            variant.image_1920 = variant.image_variant_1920 or variant.template_id.image_1920

    def _set_image_1920(self):
        for variant in self:
            if (
                # Removing an image that is only set on the template: remove it there.
                (not variant.image_1920 and not variant.image_variant_1920)
                # Adding an image while the template has none: set it on the template.
                or (variant.image_1920 and not variant.template_id.image_1920)
                # Single variant: the image always belongs to the template.
                or self.search_count([('template_id', '=', variant.template_id.id), ('active', '=', True)]) <= 1
            ):
                variant.image_variant_1920 = False
                variant.template_id.image_1920 = variant.image_1920
            else:
                variant.image_variant_1920 = variant.image_1920

    def _compute_image_1024(self):
        for variant in self:
            variant.image_1024 = variant.image_variant_1024 or variant.template_id.image_1024

    def _compute_image_512(self):
        for variant in self:
            variant.image_512 = variant.image_variant_512 or variant.template_id.image_512

    def _compute_image_256(self):
        for variant in self:
            variant.image_256 = variant.image_variant_256 or variant.template_id.image_256

    def _compute_image_128(self):
        for variant in self:
            variant.image_128 = variant.image_variant_128 or variant.template_id.image_128

    @api.depends('template_id.write_date')
    def _compute_write_date(self):
        for variant in self:
            dates = [date for date in (variant.write_date, variant.template_id.write_date) if date]
            variant.write_date = max(dates) if dates else self.env.cr.now()

    def _compute_bom_count(self):
        Bom = self.env['x_item.bom']
        for variant in self:
            if not variant._origin.id:
                variant.bom_count = 0
                continue
            variant.bom_count = Bom.search_count([
                '|', ('product_id', '=', variant._origin.id),
                '&', ('product_id', '=', False), ('product_tmpl_id', '=', variant.template_id._origin.id),
            ])

    def _compute_used_in_bom_count(self):
        Bom = self.env['x_item.bom']
        for variant in self:
            variant.used_in_bom_count = Bom.search_count(
                [('bom_line_ids.product_id', '=', variant._origin.id)]) if variant._origin.id else 0

    @api.depends('name', 'default_code', 'template_id.default_code', 'product_template_attribute_value_ids')
    @api.depends_context('display_default_code')
    def _compute_display_name(self):
        show_code = self.env.context.get('display_default_code', True)
        for variant in self:
            name = variant.name or ''
            combination = variant.product_template_attribute_value_ids._get_combination_name()
            if combination:
                name = f"{name} ({combination})"
            variant.display_name = f"[{variant.code}] {name}" if show_code and variant.code else name

    # -------------------------------------------------------------------------
    # Onchange / constraints
    # -------------------------------------------------------------------------

    @api.onchange('uom_id')
    def _onchange_uom_id(self):
        # On the template `uom_po_id` follows `uom_id` through a stored compute;
        # here it is a delegated field, so mirror that behaviour in the form.
        if self.uom_id:
            self.uom_po_id = self.uom_id

    @api.onchange('default_code')
    def _onchange_default_code(self):
        if not self.default_code:
            return
        domain = [('default_code', '=', self.default_code)]
        if self.id.origin:
            domain.append(('id', '!=', self.id.origin))
        if self.env['x_item.variant'].search(domain, limit=1):
            return {'warning': {
                'title': _("Note:"),
                'message': _("The Internal Reference '%s' already exists.", self.default_code),
            }}

    @api.constrains('barcode')
    def _check_barcode_uniqueness(self):
        """A barcode, when set, identifies a single variant (within a company;
        variants shared between companies conflict with every company)."""
        for variant in self.filtered('barcode'):
            domain = [('barcode', '=', variant.barcode), ('id', '!=', variant.id)]
            if variant.company_id:
                domain.append(('company_id', 'in', [False, variant.company_id.id]))
            duplicate = self.sudo().with_context(active_test=False).search(domain, limit=1)
            if duplicate:
                raise ValidationError(_(
                    "The barcode \"%(barcode)s\" is already assigned to the variant %(variant)s.",
                    barcode=variant.barcode, variant=duplicate.display_name))

    @api.constrains('product_template_attribute_value_ids', 'template_id', 'active')
    def _check_combination(self):
        for variant in self:
            values = variant.product_template_attribute_value_ids
            if values.template_id - variant.template_id:
                raise ValidationError(_(
                    "The attribute values of the variant %s must belong to its own item template.",
                    variant.display_name))
            if len(values.attribute_line_id) != len(values):
                raise ValidationError(_(
                    "The variant %s cannot have several values for the same attribute.",
                    variant.display_name))
        # Friendly counterpart of the partial unique index created in `init`.
        for template in self.filtered('active').template_id:
            seen = {}
            for variant in template.with_context(active_test=False).variant_ids.filtered('active'):
                key = variant.combination_indices or ''
                if key in seen:
                    raise ValidationError(_(
                        "The variants %(variant)s and %(other)s of %(item)s have the same attribute"
                        " combination. Each combination can only be used by one active variant.",
                        variant=variant.display_name,
                        other=seen[key].display_name,
                        item=template.display_name))
                seen[key] = variant

    @api.ondelete(at_uninstall=False)
    def _unlink_except_used_in_bom(self):
        if self.env['x_item.bom'].with_context(active_test=False).search_count(
                ['|', ('product_id', 'in', self.ids), ('bom_line_ids.product_id', 'in', self.ids)],
                limit=1):
            raise UserError(_(
                "You cannot delete a variant used in a bill of materials (as finished item or as"
                " component). Archive it instead."))

    # -------------------------------------------------------------------------
    # CRUD
    # -------------------------------------------------------------------------

    @api.model_create_multi
    def create(self, vals_list):
        # The flag tells the delegated template creation not to generate its
        # own variant: the variant being created is that variant.
        variants = super(ItemVariant, self.with_context(create_item_variant=False)).create(vals_list)
        # Do not leak the flag to the caller (it would disable variant
        # generation on later template writes made through these records).
        return variants.with_env(self.env)

    def unlink(self):
        variants_to_unlink = self.env['x_item.variant']
        templates_to_unlink = self.env['x_item.template']
        for variant in self:
            # Keep the variant image if the template has none.
            if variant.image_variant_1920 and not variant.template_id.image_1920:
                variant.template_id.image_1920 = variant.image_variant_1920
            # The variant may already be gone with its template.
            if not variant.exists():
                continue
            # Deleting the last variant (active or archived) deletes the template.
            other_variants = self.with_context(active_test=False).search(
                [('template_id', '=', variant.template_id.id), ('id', '!=', variant.id)], limit=1)
            if not other_variants:
                templates_to_unlink |= variant.template_id
            variants_to_unlink |= variant
        res = super(ItemVariant, variants_to_unlink).unlink()
        # After super(): the template deletion would cascade on the variants.
        templates_to_unlink.unlink()
        return res

    def _unlink_or_archive(self, check_access=True):
        """Unlink the variants, or archive those that cannot be deleted (still
        referenced, e.g. by a BoM). Batch first, then dichotomy on failure."""
        if check_access:
            self.check_access_rights('unlink')
            self.check_access_rule('unlink')
            self.check_access_rights('write')
            self.check_access_rule('write')
            self = self.sudo()
        try:
            with self.env.cr.savepoint(), tools.mute_logger('odoo.sql_db'):
                self.unlink()
        except Exception:
            # Any kind of failure: fall back on smaller batches, then archive.
            if len(self) > 1:
                self[:len(self) // 2]._unlink_or_archive(check_access=False)
                self[len(self) // 2:]._unlink_or_archive(check_access=False)
            elif self.active:
                self.write({'active': False})

    def copy(self, default=None):
        """Variants derive from their template configuration: duplicating a
        variant duplicates its template and returns the first new variant."""
        self.ensure_one()
        template = self.template_id.copy(default=default)
        return template.product_variant_id

    def toggle_active(self):
        """Archive the template when its last active variant is archived, and
        restore it when one of its variants is restored."""
        result = super().toggle_active()
        templates_to_deactivate = self.filtered(
            lambda v: v.template_id.active and not v.template_id.variant_ids).template_id
        templates_to_activate = self.filtered(
            lambda v: not v.template_id.active and v.template_id.variant_ids).template_id
        (templates_to_deactivate + templates_to_activate).toggle_active()
        return result

    # -------------------------------------------------------------------------
    # Business helpers
    # -------------------------------------------------------------------------

    def _match_all_variant_values(self, template_attribute_values):
        """True if the variant has all the given values; when several values of
        the same attribute are given, one of them is enough."""
        self.ensure_one()
        return len(self.product_template_attribute_value_ids & template_attribute_values) \
            == len(template_attribute_values.attribute_id)

    # -------------------------------------------------------------------------
    # Actions
    # -------------------------------------------------------------------------

    def open_template(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'x_item.template',
            'view_mode': 'form',
            'res_id': self.template_id.id,
            'target': 'current',
        }

    def action_view_bom(self):
        """BoMs of this variant: variant-specific ones + template-wide ones."""
        # Built in Python (no XML ID lookup) so it does not depend on the
        # module technical name.
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _("Bills of Materials"),
            'res_model': 'x_item.bom',
            'view_mode': 'tree,form',
            'domain': [
                '|', ('product_id', '=', self.id),
                '&', ('product_id', '=', False), ('product_tmpl_id', '=', self.template_id.id),
            ],
            'context': {
                'default_product_tmpl_id': self.template_id.id,
                'default_product_id': self.id,
                'default_company_id': self.company_id.id or self.env.company.id,
            },
        }

    def action_used_in_bom(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _("Used In"),
            'res_model': 'x_item.bom',
            'view_mode': 'tree,form',
            'domain': [('bom_line_ids.product_id', '=', self.id)],
            'context': {'create': False},
        }
