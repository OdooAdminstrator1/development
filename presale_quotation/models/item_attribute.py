# -*- coding: utf-8 -*-
from random import randint

from odoo import api, fields, models, _
from odoo.exceptions import UserError


class ItemAttribute(models.Model):
    """Equivalent of ``product.attribute`` (e.g. "Color", "Size").

    Every attribute generates variants instantly (the standard "Instantly"
    creation mode); the dynamic / no-variant modes are intentionally left out.
    """
    _name = 'x_item.attribute'
    _description = "Item Attribute"
    _order = 'sequence, id'

    name = fields.Char(string="Attribute", required=True, translate=True)
    sequence = fields.Integer(string="Sequence", default=20, index=True,
                              help="Determine the display order")
    value_ids = fields.One2many(
        comodel_name='x_item.attribute.value',
        inverse_name='attribute_id',
        string="Values", copy=True)
    attribute_line_ids = fields.One2many(
        comodel_name='x_item.template.attribute.line',
        inverse_name='attribute_id',
        string="Lines")
    template_ids = fields.Many2many(
        comodel_name='x_item.template',
        string="Related Items",
        compute='_compute_template_ids')
    number_related_templates = fields.Integer(
        string="Related Items Count",
        compute='_compute_template_ids')

    @api.depends('attribute_line_ids.active', 'attribute_line_ids.template_id')
    def _compute_template_ids(self):
        for attribute in self:
            templates = attribute.with_context(active_test=False).attribute_line_ids.template_id
            attribute.template_ids = templates
            attribute.number_related_templates = len(templates)

    def write(self, vals):
        # Re-sequencing an attribute changes the order of prefetched one2many
        # values (attribute lines, variant names): flush + invalidate like core.
        invalidate = 'sequence' in vals and any(rec.sequence != vals['sequence'] for rec in self)
        res = super().write(vals)
        if invalidate:
            self.env.flush_all()
            self.env.invalidate_all()
        return res

    @api.ondelete(at_uninstall=False)
    def _unlink_except_used_on_template(self):
        for attribute in self:
            if attribute.number_related_templates:
                raise UserError(_(
                    "You cannot delete the attribute %(attribute)s because it is used on the"
                    " following items:\n%(items)s",
                    attribute=attribute.display_name,
                    items=", ".join(attribute.template_ids.mapped('display_name')),
                ))

    def action_open_related_templates(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _("Related Items"),
            'res_model': 'x_item.template',
            'view_mode': 'tree,form',
            'domain': [('id', 'in', self.template_ids.ids)],
        }


class ItemAttributeValue(models.Model):
    """Equivalent of ``product.attribute.value`` (e.g. "Red", "XL")."""
    _name = 'x_item.attribute.value'
    _description = "Item Attribute Value"
    # Keep in sync with the ordering used to build variant names.
    _order = 'attribute_id, sequence, id'

    def _get_default_color(self):
        return randint(1, 11)

    name = fields.Char(string="Value", required=True, translate=True)
    sequence = fields.Integer(string="Sequence", index=True,
                              help="Determine the display order")
    attribute_id = fields.Many2one(
        comodel_name='x_item.attribute',
        string="Attribute",
        required=True, ondelete='cascade', index=True,
        help="The attribute cannot be changed once the value is used on at least one item.")
    # Inverse side of `x_item.template.attribute.line.value_ids` (same relation table).
    line_ids = fields.Many2many(
        comodel_name='x_item.template.attribute.line',
        relation='x_item_attribute_value_template_line_rel',
        column1='value_id',
        column2='line_id',
        string="Attribute Lines",
        copy=False)
    is_used_on_templates = fields.Boolean(
        string="Used on Items", compute='_compute_is_used_on_templates')
    default_extra_price = fields.Float(
        string="Default Extra Price", digits='Item Price',
        help="Extra price proposed when this value is added to an item template.")
    color = fields.Integer(string="Color Index", default=_get_default_color)

    _sql_constraints = [
        ('value_attribute_uniq',
         'unique (name, attribute_id)',
         "You cannot create two values with the same name for the same attribute."),
    ]

    @api.depends('line_ids')
    def _compute_is_used_on_templates(self):
        for value in self:
            value.is_used_on_templates = bool(value.line_ids)

    @api.depends('attribute_id')
    @api.depends_context('show_attribute')
    def _compute_display_name(self):
        """Show "Attribute: Value" everywhere except where the attribute is
        already visible (template attribute lines pass show_attribute=False)."""
        if not self.env.context.get('show_attribute', True):
            return super()._compute_display_name()
        for value in self:
            value.display_name = f"{value.attribute_id.name}: {value.name}"

    def write(self, vals):
        if 'attribute_id' in vals:
            for value in self:
                if value.attribute_id.id != vals['attribute_id'] and value.is_used_on_templates:
                    raise UserError(_(
                        "You cannot change the attribute of the value %(value)s because it is"
                        " used on the following items: %(items)s",
                        value=value.display_name,
                        items=", ".join(value.line_ids.template_id.mapped('display_name')),
                    ))
        invalidate = 'sequence' in vals and any(rec.sequence != vals['sequence'] for rec in self)
        res = super().write(vals)
        if invalidate:
            self.env.flush_all()
            self.env.invalidate_all()
        return res

    @api.ondelete(at_uninstall=False)
    def _unlink_except_used_on_template(self):
        for value in self:
            if value.is_used_on_templates:
                raise UserError(_(
                    "You cannot delete the value %(value)s because it is used on the following"
                    " items:\n%(items)s",
                    value=value.display_name,
                    items=", ".join(value.line_ids.template_id.mapped('display_name')),
                ))
            # Archived template values keep a (restricted) link with the
            # variants that used them: report it instead of a raw SQL error.
            linked_variants = self.env['x_item.template.attribute.value'].search(
                [('attribute_value_id', '=', value.id)]
            ).with_context(active_test=False).ptav_variant_ids
            if linked_variants:
                raise UserError(_(
                    "You cannot delete the value %s because it was used in some item variants.",
                    value.display_name,
                ))
