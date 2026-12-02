# -*- coding: utf-8 -*-
from odoo import api, fields, models, tools, _
from odoo.exceptions import UserError, ValidationError
from odoo.fields import Command


class ItemTemplateAttributeLine(models.Model):
    """Equivalent of ``product.template.attribute.line``.

    One line = one attribute used on a template + the values selected for it.
    Lines are the user-facing configuration; for every selected value the line
    materializes an ``x_item.template.attribute.value`` (PTAV), and variants are
    built from PTAV combinations.

    Like core, lines/values that are still referenced by (possibly archived)
    variants are *archived* instead of deleted so variant history is kept and
    re-adding the same attribute/value re-uses the existing variants.
    """
    _name = 'x_item.template.attribute.line'
    _description = "Item Template Attribute Line"
    _rec_name = 'attribute_id'
    _rec_names_search = ['attribute_id', 'value_ids']
    _order = 'sequence, attribute_id, id'

    active = fields.Boolean(default=True)
    template_id = fields.Many2one(
        comodel_name='x_item.template',
        string="Item Template",
        required=True, ondelete='cascade', index=True)
    sequence = fields.Integer(string="Sequence", default=10)
    attribute_id = fields.Many2one(
        comodel_name='x_item.attribute',
        string="Attribute",
        required=True, ondelete='restrict', index=True)
    value_ids = fields.Many2many(
        comodel_name='x_item.attribute.value',
        relation='x_item_attribute_value_template_line_rel',
        column1='line_id',
        column2='value_id',
        string="Values",
        domain="[('attribute_id', '=', attribute_id)]",
        ondelete='restrict')
    value_count = fields.Integer(compute='_compute_value_count', store=True)
    template_value_ids = fields.One2many(
        comodel_name='x_item.template.attribute.value',
        inverse_name='attribute_line_id',
        string="Template Attribute Values")

    @api.depends('value_ids')
    def _compute_value_count(self):
        for line in self:
            line.value_count = len(line.value_ids)

    @api.onchange('attribute_id')
    def _onchange_attribute_id(self):
        self.value_ids = self.value_ids.filtered(lambda v: v.attribute_id == self.attribute_id)

    @api.constrains('active', 'value_ids', 'attribute_id')
    def _check_valid_values(self):
        for line in self:
            if line.active and not line.value_ids:
                raise ValidationError(_(
                    "The attribute %(attribute)s must have at least one value for the item %(item)s.",
                    attribute=line.attribute_id.display_name,
                    item=line.template_id.display_name,
                ))
            for value in line.value_ids:
                if value.attribute_id != line.attribute_id:
                    raise ValidationError(_(
                        "On the item %(item)s you cannot associate the value %(value)s"
                        " with the attribute %(attribute)s because they do not match.",
                        item=line.template_id.display_name,
                        value=value.display_name,
                        attribute=line.attribute_id.display_name,
                    ))

    @api.model_create_multi
    def create(self, vals_list):
        """Re-activate an archived line of the same template/attribute instead
        of creating a new one, so its archived values (and the variants built on
        them) can be re-used."""
        create_values = []
        activated_lines = self.env['x_item.template.attribute.line']
        for value in vals_list:
            vals = dict(value, active=value.get('active', True))
            # Searched at each step so a line re-activated for a previous
            # entry of `vals_list` is not matched twice.
            archived_line = self.search([
                ('active', '=', False),
                ('template_id', '=', vals.pop('template_id', 0)),
                ('attribute_id', '=', vals.pop('attribute_id', 0)),
            ], limit=1)
            if archived_line:
                # Postpone the values/variants update until all lines are done.
                archived_line.with_context(update_template_attribute_values=False).write(vals)
                activated_lines += archived_line
            else:
                create_values.append(value)
        lines = activated_lines + super().create(create_values)
        if self.env.context.get('create_item_variant', True):
            lines._update_template_attribute_values()
        return lines

    def write(self, vals):
        if 'template_id' in vals:
            for line in self:
                if line.template_id.id != vals['template_id']:
                    raise UserError(_(
                        "You cannot move the attribute %(attribute)s from the item"
                        " %(item_src)s to another item.",
                        attribute=line.attribute_id.display_name,
                        item_src=line.template_id.display_name,
                    ))
        if 'attribute_id' in vals:
            for line in self:
                if line.attribute_id.id != vals['attribute_id']:
                    raise UserError(_(
                        "On the item %(item)s you cannot transform the attribute"
                        " %(attribute)s into another attribute.",
                        item=line.template_id.display_name,
                        attribute=line.attribute_id.display_name,
                    ))
        # Clear the values while archiving so the line is clean if re-activated.
        if not vals.get('active', True):
            vals['value_ids'] = [Command.clear()]
        res = super().write(vals)
        if 'active' in vals:
            self.env.flush_all()
            self.env['x_item.template'].invalidate_model(['attribute_line_ids'])
        if self.env.context.get('update_template_attribute_values', True):
            self._update_template_attribute_values()
        return res

    def unlink(self):
        """Delete the lines when possible, archive them otherwise (i.e. when a
        value is still used by a variant that cannot be deleted)."""
        # Removing the values first clears most blocking references.
        self.template_value_ids._only_active().unlink()
        templates = self.template_id
        lines_to_archive = self.env['x_item.template.attribute.line']
        for line in self:
            try:
                with self.env.cr.savepoint(), tools.mute_logger('odoo.sql_db'):
                    super(ItemTemplateAttributeLine, line).unlink()
            except Exception:
                lines_to_archive += line
        lines_to_archive.action_archive()
        # Archiving goes through write() which already refreshes the variants.
        (templates - lines_to_archive.template_id).exists()._create_variant_ids()
        return True

    def _update_template_attribute_values(self):
        """Synchronize the template attribute values (PTAVs) of each line with
        its `value_ids`: create the missing ones, re-activate archived ones, and
        delete (or archive) the ones whose value was removed. Then refresh the
        variants of the impacted templates."""
        TemplateValue = self.env['x_item.template.attribute.value']
        values_to_create = []
        values_to_unlink = TemplateValue
        for line in self:
            values_to_activate = TemplateValue
            remaining_values = line.value_ids
            for ptav in line.template_value_ids:
                if ptav.attribute_value_id not in remaining_values:
                    # Already-archived PTAVs could not be deleted before: skip.
                    if ptav.ptav_active:
                        values_to_unlink += ptav
                else:
                    remaining_values -= ptav.attribute_value_id
                    if not ptav.ptav_active:
                        values_to_activate += ptav

            for value in remaining_values:
                # The line may have been deleted and re-created for the same
                # attribute: look for an archived PTAV on the whole template.
                ptav = TemplateValue.search([
                    ('ptav_active', '=', False),
                    ('template_id', '=', line.template_id.id),
                    ('attribute_id', '=', line.attribute_id.id),
                    ('attribute_value_id', '=', value.id),
                ], limit=1)
                if ptav:
                    ptav.write({'ptav_active': True, 'attribute_line_id': line.id})
                    values_to_unlink -= ptav
                else:
                    values_to_create.append({
                        'attribute_value_id': value.id,
                        'attribute_line_id': line.id,
                        'price_extra': value.default_extra_price,
                    })
            # Applied per line so a following line can re-use an archived value.
            values_to_activate.write({'ptav_active': True})
            values_to_unlink.write({'ptav_active': False})
        if values_to_unlink:
            values_to_unlink.unlink()
        TemplateValue.create(values_to_create)
        self.template_id.exists()._create_variant_ids()

    def action_open_attribute_values(self):
        """'Configure' button: edit the extra price of each value of the line."""
        return {
            'type': 'ir.actions.act_window',
            'name': _("Item Variant Values"),
            'res_model': 'x_item.template.attribute.value',
            'view_mode': 'tree,form',
            'domain': [('id', 'in', self.template_value_ids.ids)],
            'views': [
                (self.env.ref('Customer_products.x_item_template_attribute_value_view_tree').id, 'list'),
                (self.env.ref('Customer_products.x_item_template_attribute_value_view_form').id, 'form'),
            ],
            'context': {'search_default_active': 1},
        }


class ItemTemplateAttributeValue(models.Model):
    """Equivalent of ``product.template.attribute.value`` (PTAV).

    Materialized link between a template and an attribute value, carrying the
    template-specific extra price. Variants reference PTAVs (not raw attribute
    values), which is what makes a combination unique per template.
    """
    _name = 'x_item.template.attribute.value'
    _description = "Item Template Attribute Value"
    _order = 'attribute_line_id, attribute_value_id, id'

    # Not `active`: values must stay visible by default (no active_test).
    ptav_active = fields.Boolean(string="Active", default=True)
    name = fields.Char(string="Value", related='attribute_value_id.name')
    attribute_value_id = fields.Many2one(
        comodel_name='x_item.attribute.value',
        string="Attribute Value",
        required=True, ondelete='cascade', index=True)
    attribute_line_id = fields.Many2one(
        comodel_name='x_item.template.attribute.line',
        string="Attribute Line",
        required=True, ondelete='cascade', index=True)
    price_extra = fields.Float(
        string="Value Price Extra",
        default=0.0,
        digits='Item Price',
        help="Extra price for the variant with this attribute value on sales price."
             " e.g. 200 price extra, 1000 + 200 = 1200.")
    currency_id = fields.Many2one(related='attribute_line_id.template_id.currency_id')
    template_id = fields.Many2one(
        related='attribute_line_id.template_id', store=True, index=True)
    attribute_id = fields.Many2one(
        related='attribute_line_id.attribute_id', store=True, index=True)
    # Inverse side of `x_item.variant.product_template_attribute_value_ids`.
    ptav_variant_ids = fields.Many2many(
        comodel_name='x_item.variant',
        relation='x_item_variant_combination',
        column1='ptav_id',
        column2='variant_id',
        string="Related Variants",
        readonly=True)
    color = fields.Integer(related='attribute_value_id.color')

    _sql_constraints = [
        ('attribute_value_unique',
         'unique(attribute_line_id, attribute_value_id)',
         "Each value should be defined only once per attribute per item."),
    ]

    @api.constrains('attribute_line_id', 'attribute_value_id')
    def _check_valid_values(self):
        for ptav in self:
            if ptav.ptav_active and ptav.attribute_value_id not in ptav.attribute_line_id.value_ids:
                raise ValidationError(_(
                    "The value %(value)s is not defined for the attribute %(attribute)s"
                    " on the item %(item)s.",
                    value=ptav.attribute_value_id.display_name,
                    attribute=ptav.attribute_id.display_name,
                    item=ptav.template_id.display_name,
                ))

    @api.model_create_multi
    def create(self, vals_list):
        if any('ptav_variant_ids' in vals for vals in vals_list):
            # The relation must be written from the variant side so that the
            # variant combination index gets recomputed.
            raise UserError(_("You cannot update related variants from the values."
                              " Please update related values from the variants."))
        return super().create(vals_list)

    def write(self, vals):
        if 'ptav_variant_ids' in vals:
            raise UserError(_("You cannot update related variants from the values."
                              " Please update related values from the variants."))
        if 'attribute_value_id' in vals:
            for ptav in self:
                if ptav.attribute_value_id.id != vals['attribute_value_id']:
                    raise UserError(_(
                        "You cannot change the value of %(value)s set on item %(item)s.",
                        value=ptav.display_name,
                        item=ptav.template_id.display_name,
                    ))
        return super().write(vals)

    def unlink(self):
        """Clean up the variants using the values, then delete the values when
        possible and archive them otherwise."""
        # For single-value lines, simply drop the value from the variants
        # (counting archived values too): the variants themselves stay valid.
        single_values = self.filtered(lambda ptav: len(ptav.attribute_line_id.template_value_ids) == 1)
        for ptav in single_values:
            ptav.ptav_variant_ids.write({
                'product_template_attribute_value_ids': [Command.unlink(ptav.id)],
            })
        # Remove (or archive) the variants first to release blocking references.
        self.ptav_variant_ids._unlink_or_archive()
        values_to_archive = self.env['x_item.template.attribute.value']
        for ptav in self:
            try:
                with self.env.cr.savepoint(), tools.mute_logger('odoo.sql_db'):
                    super(ItemTemplateAttributeValue, ptav).unlink()
            except Exception:
                values_to_archive += ptav
        values_to_archive.write({'ptav_active': False})
        return True

    @api.depends('attribute_id')
    def _compute_display_name(self):
        for ptav in self:
            ptav.display_name = f"{ptav.attribute_id.name}: {ptav.name}"

    def _only_active(self):
        return self.filtered(lambda ptav: ptav.ptav_active)

    def _ids2str(self):
        """Canonical, order-independent key of a combination (stored on the
        variant and protected by a partial unique index)."""
        return ','.join(str(i) for i in sorted(self.ids))

    def _get_combination_name(self):
        """Values shown in the variant name: values of single-value lines are
        left out since they don't differentiate variants."""
        ptavs = self._filter_single_value_lines().with_prefetch(self._prefetch_ids)
        return ", ".join(ptav.name for ptav in ptavs)

    def _filter_single_value_lines(self):
        """Filter out values coming from single-value lines. Archived values
        are counted when `self` contains any (correct names for archived
        variants); otherwise only active values are counted."""
        only_active = all(ptav.ptav_active for ptav in self)
        return self.filtered(lambda ptav: not ptav._is_from_single_value_line(only_active))

    def _is_from_single_value_line(self, only_active=True):
        self.ensure_one()
        all_values = self.attribute_line_id.template_value_ids
        if only_active:
            all_values = all_values._only_active()
        return len(all_values) == 1
