# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import ValidationError


class ItemBom(models.Model):
    """Equivalent of ``mrp.bom``: the components needed to make (or to kit)
    an item template, optionally restricted to one specific variant."""
    _name = 'x_item.bom'
    _description = "Item Bill of Materials"
    _inherit = ['mail.thread']
    _rec_name = 'product_tmpl_id'
    _rec_names_search = ['product_tmpl_id', 'code']
    _order = 'sequence, id'
    _check_company_auto = True

    code = fields.Char("Reference")
    active = fields.Boolean("Active", default=True)
    sequence = fields.Integer("Sequence")
    type = fields.Selection([
        ('normal', "Manufacture this item"),
        ('phantom', "Kit"),
    ], string="BoM Type", default='normal', required=True)
    product_tmpl_id = fields.Many2one(
        'x_item.template', string="Item",
        required=True, index=True, check_company=True, ondelete='restrict', tracking=True)
    product_id = fields.Many2one(
        'x_item.variant', string="Item Variant",
        index=True, check_company=True, ondelete='restrict', tracking=True,
        domain="[('template_id', '=', product_tmpl_id)]",
        help="If a variant is set, the BoM only applies to this variant.")
    product_qty = fields.Float(
        "Quantity", default=1.0, digits='Item Unit of Measure', required=True, tracking=True,
        help="Smallest quantity of the item that this BoM produces.")
    # Follows the item UoM (like the core onchange) but stays editable.
    product_uom_id = fields.Many2one(
        'uom.uom', string="Unit of Measure",
        compute='_compute_product_uom_id', store=True, readonly=False, precompute=True,
        required=True, domain="[('category_id', '=', product_uom_category_id)]")
    product_uom_category_id = fields.Many2one(related='product_tmpl_id.uom_id.category_id')
    bom_line_ids = fields.One2many('x_item.bom.line', 'bom_id', string="Components", copy=True)
    company_id = fields.Many2one(
        'res.company', string="Company", index=True,
        default=lambda self: self.env.company)
    possible_product_template_attribute_value_ids = fields.Many2many(
        'x_item.template.attribute.value',
        compute='_compute_possible_product_template_attribute_value_ids')

    _sql_constraints = [
        ('qty_positive', 'CHECK (product_qty > 0)', "The quantity to produce must be positive!"),
    ]

    @api.depends('product_tmpl_id')
    def _compute_product_uom_id(self):
        for bom in self:
            bom.product_uom_id = bom.product_tmpl_id.uom_id

    @api.depends(
        'product_tmpl_id.attribute_line_ids.value_ids',
        'product_tmpl_id.attribute_line_ids.template_value_ids.ptav_active',
    )
    def _compute_possible_product_template_attribute_value_ids(self):
        for bom in self:
            lines = bom.product_tmpl_id.attribute_line_ids.filtered('value_ids')
            bom.possible_product_template_attribute_value_ids = lines.template_value_ids._only_active()

    @api.depends('code', 'product_tmpl_id')
    def _compute_display_name(self):
        for bom in self:
            prefix = f"{bom.code}: " if bom.code else ''
            bom.display_name = f"{prefix}{bom.product_tmpl_id.display_name or ''}"

    # -------------------------------------------------------------------------
    # Onchange
    # -------------------------------------------------------------------------

    @api.onchange('product_id')
    def _onchange_product_id(self):
        if self.product_id:
            self.product_tmpl_id = self.product_id.template_id
            # "Apply on Variants" makes no sense on a variant-specific BoM.
            self.bom_line_ids.bom_product_template_attribute_value_ids = False

    @api.onchange('product_tmpl_id')
    def _onchange_product_tmpl_id(self):
        if not self.product_tmpl_id:
            return
        if self.product_id.template_id != self.product_tmpl_id:
            self.product_id = False
        self.bom_line_ids.bom_product_template_attribute_value_ids = False
        # Suggest a distinct reference when the item already has a BoM.
        domain = [('product_tmpl_id', '=', self.product_tmpl_id.id)]
        if self.id.origin:
            domain.append(('id', '!=', self.id.origin))
        bom_count = self.search_count(domain)
        if bom_count and not self.code:
            self.code = _("%(item)s (new) %(count)s", item=self.product_tmpl_id.name, count=bom_count)

    # -------------------------------------------------------------------------
    # Constraints
    # -------------------------------------------------------------------------

    @api.constrains('product_id', 'product_tmpl_id')
    def _check_product_variant(self):
        for bom in self:
            if bom.product_id and bom.product_id.template_id != bom.product_tmpl_id:
                raise ValidationError(_(
                    "The variant %(variant)s does not belong to the item %(item)s of the BoM.",
                    variant=bom.product_id.display_name, item=bom.product_tmpl_id.display_name))

    @api.constrains('product_uom_id', 'product_tmpl_id')
    def _check_uom_category(self):
        for bom in self:
            if bom.product_uom_id.category_id != bom.product_tmpl_id.uom_id.category_id:
                raise ValidationError(_(
                    "The unit of measure %(uom)s of the BoM must be in the same category as the"
                    " unit of measure of the item %(item)s.",
                    uom=bom.product_uom_id.display_name, item=bom.product_tmpl_id.display_name))

    @api.constrains('product_id', 'product_tmpl_id', 'bom_line_ids')
    def _check_bom_lines(self):
        for bom in self:
            apply_variants = bom.bom_line_ids.bom_product_template_attribute_value_ids
            if bom.product_id and apply_variants:
                raise ValidationError(_(
                    "You cannot use the 'Apply on Variants' functionality and simultaneously"
                    " create a BoM for a specific variant."))
            for ptav in apply_variants:
                if ptav.template_id != bom.product_tmpl_id:
                    raise ValidationError(_(
                        "The attribute value %(value)s set on item %(item)s does not match the"
                        " BoM item %(bom_item)s.",
                        value=ptav.display_name, item=ptav.template_id.display_name,
                        bom_item=bom.product_tmpl_id.display_name))

    @api.constrains('active', 'product_id', 'product_tmpl_id', 'bom_line_ids')
    def _check_bom_cycle(self):
        """A BoM must not contain, directly or through the BoMs of its
        components (at any depth), the item it produces.

        Unlike core (which only follows the first BoM found for each
        component), every active BoM of a component is explored, so the check
        does not depend on BoM sequences.
        """
        Variant = self.env['x_item.variant']
        boms_by_template = {}  # template id -> active BoMs of the template
        components_cache = {}  # variant id -> components of all its active BoMs
        acyclic = set()        # variant ids already proven cycle-free

        def get_components(variant):
            if variant.id not in components_cache:
                template_id = variant.template_id.id
                if template_id not in boms_by_template:
                    boms_by_template[template_id] = self.search(
                        [('active', '=', True), ('product_tmpl_id', '=', template_id)])
                # Template-wide BoMs + BoMs specific to this variant.
                boms = boms_by_template[template_id].filtered(
                    lambda bom: not bom.product_id or bom.product_id == variant)
                components = Variant
                for bom in boms:
                    components |= bom.bom_line_ids.filtered(
                        lambda line: not line._skip_bom_line(variant)).product_id
                components_cache[variant.id] = components
            return components_cache[variant.id]

        def visit(variant, path):
            if variant in path:
                cycle = path[path.ids.index(variant.id):] | variant
                raise ValidationError(_(
                    "The current configuration is incorrect because it would create a cycle"
                    " between these items: %s.", ", ".join(cycle.mapped('display_name'))))
            if variant.id in acyclic:
                return
            for component in get_components(variant):
                visit(component, path | variant)
            acyclic.add(variant.id)

        for bom in self.filtered('active'):
            for finished in bom.product_id or bom.product_tmpl_id.variant_ids:
                visit(finished, Variant)

    # -------------------------------------------------------------------------
    # CRUD
    # -------------------------------------------------------------------------

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('product_id') and not vals.get('product_tmpl_id'):
                vals['product_tmpl_id'] = self.env['x_item.variant'].browse(vals['product_id']).template_id.id
        return super().create(vals_list)


class ItemBomLine(models.Model):
    """Equivalent of ``mrp.bom.line``: one component of a BoM."""
    _name = 'x_item.bom.line'
    _description = "Item Bill of Materials Line"
    _order = 'sequence, id'
    _rec_name = 'product_id'
    _check_company_auto = True

    bom_id = fields.Many2one(
        'x_item.bom', string="Parent BoM", required=True, index=True, ondelete='cascade')
    sequence = fields.Integer("Sequence", default=1, help="Gives the sequence order when displaying.")
    product_id = fields.Many2one(
        'x_item.variant', string="Component",
        required=True, index=True, check_company=True, ondelete='restrict')
    product_tmpl_id = fields.Many2one(
        related='product_id.template_id', string="Component Template", store=True, index=True)
    company_id = fields.Many2one(related='bom_id.company_id', store=True, index=True)
    product_qty = fields.Float("Quantity", default=1.0, digits='Item Unit of Measure', required=True)
    product_uom_id = fields.Many2one(
        'uom.uom', string="Unit of Measure",
        compute='_compute_product_uom_id', store=True, readonly=False, precompute=True,
        required=True, domain="[('category_id', '=', product_uom_category_id)]")
    product_uom_category_id = fields.Many2one(related='product_id.uom_id.category_id')
    parent_product_tmpl_id = fields.Many2one(related='bom_id.product_tmpl_id', string="Parent Item")
    possible_bom_product_template_attribute_value_ids = fields.Many2many(
        related='bom_id.possible_product_template_attribute_value_ids')
    bom_product_template_attribute_value_ids = fields.Many2many(
        'x_item.template.attribute.value',
        relation='x_item_bom_line_ptav_rel',
        column1='bom_line_id',
        column2='ptav_id',
        string="Apply on Variants",
        ondelete='restrict',
        domain="[('id', 'in', possible_bom_product_template_attribute_value_ids)]",
        help="Variants of the BoM item for which this component is needed"
             " (empty = all variants).")

    _sql_constraints = [
        ('bom_qty_positive', 'CHECK (product_qty > 0)', "Component quantities must be positive!"),
    ]

    @api.depends('product_id')
    def _compute_product_uom_id(self):
        for line in self:
            line.product_uom_id = line.product_id.uom_id

    @api.constrains('product_id', 'product_uom_id')
    def _check_uom_category(self):
        for line in self:
            if line.product_uom_id.category_id != line.product_id.uom_id.category_id:
                raise ValidationError(_(
                    "The unit of measure %(uom)s of the component %(component)s must be in the same"
                    " category as the component unit of measure (%(item_uom)s).",
                    uom=line.product_uom_id.display_name,
                    component=line.product_id.display_name,
                    item_uom=line.product_id.uom_id.display_name))

    @api.constrains('product_id', 'bom_id', 'bom_product_template_attribute_value_ids')
    def _check_bom_structure(self):
        # Lines may be written directly (import, API) and not only through the
        # BoM form: re-run the BoM level checks for their BoMs.
        boms = self.bom_id
        boms._check_bom_lines()
        boms._check_bom_cycle()

    def _skip_bom_line(self, variant):
        """True if the line does not apply to the given finished variant."""
        self.ensure_one()
        return not variant._match_all_variant_values(self.bom_product_template_attribute_value_ids)
