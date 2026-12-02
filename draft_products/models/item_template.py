# -*- coding: utf-8 -*-
import itertools

from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError
from odoo.fields import Command


class ItemTemplate(models.Model):
    """Equivalent of ``product.template``.

    The template holds everything shared by its variants. Variants are
    ``x_item.variant`` records that *delegate* to the template (``_inherits``),
    exactly like ``product.product`` delegates to ``product.template``: every
    template field is readable/writable from the variant, while variant-specific
    fields (internal reference, barcode, cost, image, active) live on the
    variant table.

    Variant-specific fields are also exposed on the template (cost, barcode) as
    computed fields with inverse, so a single-variant item can be managed from
    the template form only (core "single variant" workflow).
    """
    _name = 'x_item.template'
    _description = "Item Template"
    _inherit = ['mail.thread', 'mail.activity.mixin', 'image.mixin']
    _order = 'priority desc, sequence, name, id'
    _rec_names_search = ['name', 'default_code', 'variant_ids.default_code']
    _check_company_domain = models.check_company_domain_parent_of

    def _get_default_uom_id(self):
        return self.env.ref('uom.product_uom_unit', raise_if_not_found=False)

    name = fields.Char("Name", index='trigram', required=True, translate=True)
    sequence = fields.Integer("Sequence", default=1,
                              help="Gives the sequence order when displaying a list of items.")
    active = fields.Boolean("Active", default=True, tracking=True,
                            help="If unchecked, it will allow you to hide the item without removing it.")
    priority = fields.Selection([('0', "Normal"), ('1', "Favorite")], string="Favorite", default='0')
    description = fields.Html("Description", translate=True)
    description_sale = fields.Text(
        "Sales Description", translate=True,
        help="A description of the item that you want to communicate to your customers.")

    # Template-level internal reference. Variants have their own reference
    # and fall back to this one when they don't define it (see `code`).
    default_code = fields.Char("Internal Reference", index=True, copy=False, tracking=True)
    # Barcodes are unique per variant: the template field is a proxy to the
    # single variant (like core).
    barcode = fields.Char(
        "Barcode", compute='_compute_barcode', inverse='_set_barcode', search='_search_barcode')

    uom_id = fields.Many2one(
        'uom.uom', "Unit of Measure",
        default=_get_default_uom_id, required=True, tracking=True,
        help="Default unit of measure used for all operations.")
    uom_name = fields.Char(related='uom_id.name', string="Unit of Measure Name")
    uom_category_id = fields.Many2one(related='uom_id.category_id')
    # Defaults from (and follows) `uom_id`, like the core onchange, but as a
    # stored editable compute so it is also set on programmatic creation.
    uom_po_id = fields.Many2one(
        'uom.uom', "Purchase UoM",
        compute='_compute_uom_po_id', store=True, readonly=False, precompute=True,
        required=True, domain="[('category_id', '=', uom_category_id)]",
        help="Default unit of measure used for purchases. It must be in the same"
             " category as the default unit of measure.")

    currency_id = fields.Many2one('res.currency', "Currency", compute='_compute_currency_id')
    cost_currency_id = fields.Many2one('res.currency', "Cost Currency", compute='_compute_cost_currency_id')
    list_price = fields.Float(
        "Sales Price", default=1.0, digits='Item Price', tracking=True,
        help="Base price at which the item is sold. Variants add their attribute extra prices.")
    # Cost is company dependent and stored on the variant; the template value
    # mirrors the single variant (empty when there are several variants).
    standard_price = fields.Float(
        "Cost", compute='_compute_standard_price', inverse='_set_standard_price',
        search='_search_standard_price', digits='Item Price',
        help="Cost of the item. Managed per variant when the item has several variants.")

    company_id = fields.Many2one('res.company', "Company", index=True)

    attribute_line_ids = fields.One2many(
        'x_item.template.attribute.line', 'template_id', string="Item Attributes", copy=True)
    variant_ids = fields.One2many('x_item.variant', 'template_id', string="Variants")
    # First variant, mostly useful for single-variant items.
    product_variant_id = fields.Many2one(
        'x_item.variant', string="Item Variant", compute='_compute_product_variant_id')
    product_variant_count = fields.Integer(
        "# Variants", compute='_compute_product_variant_count')

    bom_ids = fields.One2many('x_item.bom', 'product_tmpl_id', string="Bills of Materials")
    bom_line_ids = fields.One2many('x_item.bom.line', 'product_tmpl_id', string="BoM Components")
    bom_count = fields.Integer("# Bills of Materials", compute='_compute_bom_count')
    used_in_bom_count = fields.Integer("# BoM Where Used", compute='_compute_used_in_bom_count')

    # -------------------------------------------------------------------------
    # Compute / inverse / search
    # -------------------------------------------------------------------------

    @api.depends('company_id')
    def _compute_currency_id(self):
        main_company = self.env['res.company']._get_main_company()
        for template in self:
            template.currency_id = template.company_id.sudo().currency_id.id or main_company.currency_id.id

    @api.depends('company_id')
    @api.depends_context('company')
    def _compute_cost_currency_id(self):
        env_currency_id = self.env.company.currency_id.id
        for template in self:
            template.cost_currency_id = template.company_id.currency_id.id or env_currency_id

    @api.depends('uom_id')
    def _compute_uom_po_id(self):
        for template in self:
            template.uom_po_id = template.uom_id

    def _compute_template_field_from_variant_field(self, fname, default=False):
        """Value of the single variant, `default` when there are several."""
        for template in self:
            variant_count = len(template.variant_ids)
            if variant_count == 1:
                template[fname] = template.variant_ids[fname]
            elif variant_count == 0 and self.env.context.get('active_test', True):
                # No active variant (e.g. archived item): retry with archived ones.
                template.with_context(active_test=False)._compute_template_field_from_variant_field(
                    fname, default=default)
            else:
                template[fname] = default

    def _set_variant_field(self, fname):
        """Propagate a template value to its single variant."""
        for template in self:
            if len(template.variant_ids) == 1:
                template.variant_ids[fname] = template[fname]
            elif not template.variant_ids:
                archived_variants = template.with_context(active_test=False).variant_ids
                if len(archived_variants) == 1:
                    archived_variants[fname] = template[fname]

    @api.depends_context('company')
    @api.depends('variant_ids.standard_price')
    def _compute_standard_price(self):
        self._compute_template_field_from_variant_field('standard_price')

    def _set_standard_price(self):
        self._set_variant_field('standard_price')

    def _search_standard_price(self, operator, value):
        return [('variant_ids.standard_price', operator, value)]

    @api.depends('variant_ids.barcode')
    def _compute_barcode(self):
        self._compute_template_field_from_variant_field('barcode')

    def _set_barcode(self):
        self._set_variant_field('barcode')

    def _search_barcode(self, operator, value):
        query = self.with_context(active_test=False)._search([('variant_ids.barcode', operator, value)])
        return [('id', 'in', query)]

    @api.depends('variant_ids')
    def _compute_product_variant_id(self):
        for template in self:
            template.product_variant_id = template.variant_ids[:1].id

    @api.depends('variant_ids.template_id', 'variant_ids.active')
    def _compute_product_variant_count(self):
        for template in self:
            template.product_variant_count = len(template.variant_ids)

    def _compute_bom_count(self):
        counts = {
            template.id: count
            for template, count in self.env['x_item.bom']._read_group(
                [('product_tmpl_id', 'in', self.ids)], ['product_tmpl_id'], ['__count'])
        }
        for template in self:
            template.bom_count = counts.get(template._origin.id, 0)

    def _compute_used_in_bom_count(self):
        for template in self:
            template.used_in_bom_count = self.env['x_item.bom'].search_count(
                [('bom_line_ids.product_tmpl_id', '=', template._origin.id)]) if template._origin.id else 0

    @api.depends('name', 'default_code')
    def _compute_display_name(self):
        for template in self:
            if not template.name:
                template.display_name = False
            elif template.default_code:
                template.display_name = f"[{template.default_code}] {template.name}"
            else:
                template.display_name = template.name

    # -------------------------------------------------------------------------
    # Onchange / constraints
    # -------------------------------------------------------------------------

    @api.onchange('default_code')
    def _onchange_default_code(self):
        if not self.default_code:
            return
        domain = [('default_code', '=', self.default_code)]
        if self.id.origin:
            domain.append(('id', '!=', self.id.origin))
        if self.env['x_item.template'].search(domain, limit=1):
            return {'warning': {
                'title': _("Note:"),
                'message': _("The Internal Reference '%s' already exists.", self.default_code),
            }}

    @api.constrains('uom_id', 'uom_po_id')
    def _check_uom(self):
        for template in self:
            if template.uom_id and template.uom_po_id \
                    and template.uom_id.category_id != template.uom_po_id.category_id:
                raise ValidationError(_(
                    "The default Unit of Measure and the purchase Unit of Measure must be in"
                    " the same category."))

    @api.constrains('attribute_line_ids')
    def _check_attribute_line_unique(self):
        # Checked on the template (not the line) so that removing an attribute
        # and adding it back in the same save is allowed.
        for template in self:
            if len(template.attribute_line_ids.attribute_id) != len(template.attribute_line_ids):
                raise ValidationError(_(
                    "An attribute can only be used once on the item %s.", template.display_name))

    @api.ondelete(at_uninstall=False)
    def _unlink_except_used_in_bom(self):
        if self.env['x_item.bom'].with_context(active_test=False).search_count(
                ['|', ('product_tmpl_id', 'in', self.ids), ('bom_line_ids.product_tmpl_id', 'in', self.ids)],
                limit=1):
            raise UserError(_(
                "You cannot delete an item used in a bill of materials (as finished item or as"
                " component). Archive it instead."))

    # -------------------------------------------------------------------------
    # CRUD
    # -------------------------------------------------------------------------

    def _get_related_fields_variant_template(self):
        """Fields existing on both models whose template value is a proxy of
        the single variant value."""
        return ['barcode', 'standard_price']

    @api.model_create_multi
    def create(self, vals_list):
        templates = super().create(vals_list)
        # `create_item_variant` is False when the template is created through
        # the delegation of a variant creation: that variant is the only one.
        if self.env.context.get('create_item_variant', True):
            templates._create_variant_ids()
        # Variant-level values given at creation must reach the new variant
        # (the inverses ran before the variant existed).
        for template, vals in zip(templates, vals_list):
            related_vals = {
                fname: vals[fname]
                for fname in self._get_related_fields_variant_template()
                if vals.get(fname)
            }
            if related_vals:
                template.write(related_vals)
        return templates

    def write(self, vals):
        if 'active' in vals:
            # Archive / restore the bills of materials with the item (mrp behaviour).
            self.filtered(lambda t: t.active != bool(vals['active'])) \
                .with_context(active_test=False).bom_ids.write({'active': vals['active']})
        res = super().write(vals)
        if self.env.context.get('create_item_variant', True):
            templates_to_refresh = self if 'attribute_line_ids' in vals else self.browse()
            if vals.get('active'):
                templates_to_refresh |= self.filtered(lambda t: not t.variant_ids)
            templates_to_refresh._create_variant_ids()
        if 'active' in vals and not vals.get('active'):
            self.with_context(active_test=False).variant_ids.write({'active': False})
        if 'image_1920' in vals:
            # Variant images fall back on the template image.
            self.env['x_item.variant'].invalidate_model(
                ['image_1920', 'image_1024', 'image_512', 'image_256', 'image_128'])
        return res

    def copy(self, default=None):
        self.ensure_one()
        default = dict(default or {})
        default.setdefault('name', _("%s (copy)", self.name))
        new_template = super().copy(default=default)
        # Attribute lines are copied, but their PTAVs are re-created with the
        # default extra price: copy the template-specific extra prices over.
        for line, new_line in zip(self.attribute_line_ids, new_template.attribute_line_ids):
            for ptav, new_ptav in zip(line.template_value_ids, new_line.template_value_ids):
                if ptav.price_extra and ptav.attribute_value_id == new_ptav.attribute_value_id:
                    new_ptav.price_extra = ptav.price_extra
        return new_template

    # -------------------------------------------------------------------------
    # Variant generation
    # -------------------------------------------------------------------------

    def _prepare_variant_values(self, combination):
        self.ensure_one()
        return {
            'template_id': self.id,
            'product_template_attribute_value_ids': [Command.set(combination.ids)],
            'active': self.active,
        }

    def _create_variant_ids(self):
        """Create / re-activate / remove variants so that each template has
        exactly one active variant per combination of its active attribute
        values (cartesian product of its attribute lines).

        - Existing variants (even archived) are re-used for their combination.
        - Variants whose combination is no longer valid are deleted, or
          archived when they are still referenced (e.g. by a BoM).
        - A template without attributes gets a single variant.
        """
        if not self:
            return True
        self.env.flush_all()
        Variant = self.env['x_item.variant']
        TemplateValue = self.env['x_item.template.attribute.value']
        variant_limit = int(self.env['ir.config_parameter'].sudo().get_param(
            'Customer_products.variant_limit', 1000))

        variants_to_create = []
        variants_to_activate = Variant
        variants_to_unlink = Variant

        for template in self:
            lines = template.attribute_line_ids.filtered('value_ids')
            all_variants = template.with_context(active_test=False).variant_ids.sorted(
                lambda v: (v.active, -v.id))

            # Adding a single-value attribute must not recreate the variants:
            # append that value to the existing variants instead.
            single_value_lines = lines.filtered(lambda l: len(l.template_value_ids._only_active()) == 1)
            if single_value_lines:
                single_values = single_value_lines.template_value_ids._only_active()
                for variant in all_variants:
                    combination = variant.product_template_attribute_value_ids | single_values
                    if len(combination) == len(lines) and combination.attribute_line_id == lines:
                        variant.product_template_attribute_value_ids = combination

            # Active variants are last in `all_variants`, so they win over
            # archived variants having the same combination.
            existing_variants = {
                variant.product_template_attribute_value_ids: variant for variant in all_variants
            }

            current_variants_to_create = []
            current_variants_to_activate = Variant
            # Without any line, itertools.product() yields a single empty
            # combination: the template still gets exactly one variant.
            all_combinations = itertools.product(*[
                line.template_value_ids._only_active() for line in lines
            ])
            for combination_tuple in all_combinations:
                combination = TemplateValue.concat(*combination_tuple)
                if combination in existing_variants:
                    current_variants_to_activate += existing_variants[combination]
                else:
                    current_variants_to_create.append(template._prepare_variant_values(combination))
                    if len(current_variants_to_create) > variant_limit:
                        raise UserError(_(
                            "The number of variants to generate for %(item)s is above the allowed"
                            " limit (%(limit)s). Reduce the number of attribute values or raise the"
                            " 'Customer_products.variant_limit' system parameter.",
                            item=template.display_name, limit=variant_limit))
            variants_to_create += current_variants_to_create
            variants_to_activate += current_variants_to_activate
            variants_to_unlink += all_variants - current_variants_to_activate

        if variants_to_activate:
            variants_to_activate.write({'active': True})
        if variants_to_create:
            Variant.create(variants_to_create)
        if variants_to_unlink:
            variants_to_unlink._unlink_or_archive()
            if self.exists() != self:
                raise UserError(_(
                    "This configuration of item attributes would lead to no possible variant."
                    " Please archive or delete your item directly if intended."))

        # One2many caches must be reloaded: `_unlink_or_archive` used savepoints.
        self.env.flush_all()
        self.env.invalidate_all()
        return True

    # -------------------------------------------------------------------------
    # Actions
    # -------------------------------------------------------------------------

    def action_generate_variants(self):
        """Header button: (re)generate the variants from the attribute lines."""
        self._create_variant_ids()
        return True

    # Smart button actions are built in Python rather than read from XML IDs,
    # so they keep working whatever technical name (folder name) the module is
    # installed under. Each model has a single list/form/search view, which
    # the client picks by default.

    def action_open_variants(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _("Variants"),
            'res_model': 'x_item.variant',
            'view_mode': 'tree,form',
            'domain': [('template_id', '=', self.id)],
            'context': {'default_template_id': self.id, 'create': False},
        }

    def action_view_bom(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _("Bills of Materials"),
            'res_model': 'x_item.bom',
            'view_mode': 'tree,form',
            'domain': [('product_tmpl_id', '=', self.id)],
            'context': {
                'default_product_tmpl_id': self.id,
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
            'domain': [('bom_line_ids.product_tmpl_id', '=', self.id)],
            'context': {'create': False},
        }
