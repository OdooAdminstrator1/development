from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_compare, float_round

from .dist_common import dist_lock_wait


class DistLoadTemplate(models.Model):
    """M-06 Load template (FR-TPL-01/04, DEC-017, DEC-083)."""
    _name = 'dist.load.template'
    _description = 'Load Template'
    _order = 'name'

    name = fields.Char(required=True, translate=True)
    line_ids = fields.One2many('dist.load.template.line', 'template_id', string='Lines', copy=True)
    vehicle_ids = fields.Many2many('dist.vehicle', string='Vehicles using it', compute='_compute_vehicle_ids')
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company, index=True)
    # DEC-120 / IG-05 exception: coordination only (vehicle creation vs. archive); never a business value or a user edit
    dist_lock_seq = fields.Integer(string='Lock revision', readonly=True, copy=False, default=0)

    def _compute_vehicle_ids(self):
        """FR-TPL-04: vehicles using the template as default or alternative."""
        Vehicle = self.env['dist.vehicle']
        for tmpl in self:
            tmpl.vehicle_ids = Vehicle.search(['|', ('default_template_id', '=', tmpl.id),
                                               ('alt_template_ids', 'in', tmpl.id)]) if tmpl.id else Vehicle

    @api.constrains('line_ids')
    def _check_lines(self):
        """M-06: at least one line."""
        for tmpl in self:
            if not tmpl.line_ids:
                raise ValidationError(_('The load template %s needs at least one line.', tmpl.name))

    @api.model_create_multi
    def create(self, vals_list):
        templates = super().create(vals_list)
        templates._check_lines()  # M-06: at least one line, also when no line was given
        return templates

    def write(self, vals):
        """FR-TPL-01 / DEC-119: a template that is the default of an active vehicle cannot be archived, in any
        warehouse. Every server path that archives (write, Archive, toggle) comes here. The caller's write access and
        the template's company are checked first, as the caller; then SE-35 counts the vehicles."""
        if 'dist_lock_seq' in vals and not self.env.su:
            raise UserError(_('These fields are set by the system only: %s', self._fields['dist_lock_seq'].string))
        if 'active' in vals and not vals['active'] and not self.env.su:
            archiving = self.filtered('active')
            if archiving:
                archiving.check_access_rights('write')          # WHK or ADM (FR-TPL-01)
                archiving.check_access_rule('write')            # the template's company (RR-01)
                archiving._dist_lock_rows()                     # DEC-120: serialize with vehicle creation
                readable, hidden = archiving._dist_se35_default_use()
                if readable or hidden:
                    names = readable.mapped('display_name')
                    if hidden:                                  # NFR-USE-02: counted, never named
                        names.append(_('%s other vehicle(s) you cannot access', hidden))
                    raise UserError(_('The template is the default of %s; choose another default first.',
                                      ', '.join(names)))
        return super().write(vals)

    def _dist_lock_rows(self):
        """DEC-120: row lock on these templates (IG-05). A vehicle created with one of them as default by a transaction
        that committed after this one's snapshot makes this lock fail with a serialization error; the request is retried
        and the retry sees the vehicle."""
        self.flush_recordset()
        dist_lock_wait(self.env.cr)
        self.env.cr.execute('SELECT id FROM dist_load_template WHERE id IN %s ORDER BY id FOR UPDATE', [tuple(sorted(self.ids))])

    def _dist_lock_revision(self):
        """DEC-120 / IG-05 exception: lock exactly this template row and increment its coordination counter, so that a
        concurrent archive of the template (which updates the row) and this vehicle creation cannot both commit. Only
        ``dist_lock_seq`` changes: no business value, no ``write_date`` or ``write_uid``, nothing tracked. The caller's
        read access to the template is checked first."""
        self.ensure_one()
        self.check_access_rights('read')
        self.check_access_rule('read')
        self.flush_recordset()
        dist_lock_wait(self.env.cr)
        self.env.cr.execute('SELECT id FROM dist_load_template WHERE id = %s FOR UPDATE', [self.id])
        self.env.cr.execute('UPDATE dist_load_template SET dist_lock_seq = dist_lock_seq + 1 WHERE id = %s', [self.id])  # IG-05 DEC-120
        self.invalidate_recordset(['dist_lock_seq'])

    def _dist_se35_default_use(self):
        """SE-35 ``load_template.default_use`` (DEC-119): share locks on the active vehicles of the templates'
        companies (a default assigned by a concurrent transaction then fails this one with a serialization error and
        the request is retried), then the elevated count of those whose default is one of these templates. Nothing is
        written. Returns the vehicles the caller can read and the number of the others; hidden ids leave no trace."""
        self.env['dist.vehicle'].flush_model(['active', 'company_id', 'default_template_id'])
        self.env.cr.execute('SELECT id FROM dist_vehicle WHERE active AND company_id = ANY(%s) ORDER BY id FOR SHARE',
                            [self.mapped('company_id').ids])            # SE-35: lock only, nothing kept
        used = self.env['dist.vehicle'].sudo().search([('default_template_id', 'in', self.ids)])  # SE-35 load_template.default_use
        readable = self.env['dist.vehicle'].search([('id', 'in', used.ids)])
        return readable, len(used) - len(readable)


class DistLoadTemplateLine(models.Model):
    """M-07 Load template line (FR-TPL-02/03, BR-49, SDD-05). ``company_id`` is a stored related
    field so that the company rule RR-01 applies to lines too (Q-12)."""
    _name = 'dist.load.template.line'
    _description = 'Load Template Line'
    _order = 'template_id, id'

    template_id = fields.Many2one('dist.load.template', required=True, ondelete='cascade', index=True)
    product_id = fields.Many2one('product.product', required=True,
                                 domain="[('dist_sold_by_distributors', '=', True), ('type', '=', 'product')]")
    quantity = fields.Float(required=True, digits='Product Unit of Measure', string='Quantity (base unit)')
    packaging_id = fields.Many2one('product.packaging', domain="[('product_id', '=', product_id)]")
    packaging_qty = fields.Float(string='Packaging quantity', digits='Product Unit of Measure')
    product_uom_id = fields.Many2one(related='product_id.uom_id', string='Unit')
    company_id = fields.Many2one(related='template_id.company_id', store=True, index=True)

    _sql_constraints = [
        ('product_template_uniq', 'unique(template_id, product_id)', 'A product can appear only once in a load template.'),
    ]

    @api.onchange('packaging_id', 'packaging_qty')
    def _onchange_packaging(self):
        if self.packaging_id:
            self.quantity = self._dist_packaging_quantity(self.packaging_id, self.packaging_qty, self.product_id)

    @staticmethod
    def _dist_packaging_quantity(packaging, packaging_qty, product):
        return float_round((packaging_qty or 0.0) * packaging.qty, precision_rounding=product.uom_id.rounding)

    _DIST_PACKAGING_INPUTS = ('packaging_id', 'packaging_qty', 'product_id')

    def _dist_prepare(self, vals, current=None):
        """FR-TPL-03: quantity = packaging qty × packaging content, recomputed on the server from
        the *effective* inputs: values in ``vals``, else the current line (write), else what Odoo
        would fill in through default_get (create: context defaults, user defaults)."""
        if current is None:
            absent = [f for f in self._DIST_PACKAGING_INPUTS if f not in vals]
            effective = dict(self.default_get(absent) if absent else {}, **{
                f: vals[f] for f in self._DIST_PACKAGING_INPUTS if f in vals})
        else:
            effective = {
                'packaging_id': vals.get('packaging_id', current.packaging_id.id),
                'packaging_qty': vals.get('packaging_qty', current.packaging_qty),
                'product_id': vals.get('product_id', current.product_id.id),
            }
        if effective.get('packaging_id'):
            packaging = self.env['product.packaging'].browse(effective['packaging_id'])
            product = self.env['product.product'].browse(effective.get('product_id'))
            vals['quantity'] = self._dist_packaging_quantity(packaging, effective.get('packaging_qty'), product)
        return vals

    @api.model_create_multi
    def create(self, vals_list):
        return super().create([self._dist_prepare(dict(v)) for v in vals_list])

    def write(self, vals):
        """Packaging inputs recompute the base quantity. A quantity-only edit of a packaged line is
        checked by ``_check_packaging_quantity``. Moving lines (template_id) keeps every source
        template non-empty and stays within the company (review 13 item 2)."""
        sources = self.template_id if 'template_id' in vals else self.env['dist.load.template']
        if 'template_id' in vals and vals['template_id']:
            target = self.env['dist.load.template'].browse(vals['template_id'])
            if any(line.company_id != target.company_id for line in self):
                raise ValidationError(_('A load template line cannot move to a template of another company.'))
        if set(self._DIST_PACKAGING_INPUTS) & set(vals):
            for line in self:
                super(DistLoadTemplateLine, line).write(self._dist_prepare(dict(vals), current=line))
            res = True
        else:
            res = super().write(vals)
        if sources:
            sources.exists()._check_lines()
        return res

    @api.constrains('quantity', 'packaging_id', 'packaging_qty')
    def _check_packaging_quantity(self):
        """FR-TPL-03 / SDD-05: a packaged line's base quantity equals packaging qty × content."""
        for line in self:
            if line.packaging_id:
                expected = self._dist_packaging_quantity(line.packaging_id, line.packaging_qty, line.product_id)
                if float_compare(line.quantity, expected, precision_rounding=line.product_id.uom_id.rounding):
                    raise ValidationError(_(
                        'The quantity of %(product)s follows its packaging (%(count)s × %(packaging)s = %(qty)s). '
                        'Change the packaging quantity, or remove the packaging to enter base units.',
                        product=line.product_id.display_name, count=line.packaging_qty,
                        packaging=line.packaging_id.name, qty=expected))

    def unlink(self):
        """M-06: deleting lines must not leave a template without lines."""
        templates = self.template_id
        res = super().unlink()
        templates.exists().filtered(lambda t: not t.line_ids)._check_lines()
        return res

    @api.constrains('product_id', 'quantity', 'packaging_id')
    def _check_line(self):
        """FR-TPL-02 / BR-49 / M-07: flagged storable product, quantity > 0, packaging of the product."""
        for line in self:
            product = line.product_id
            if not product.dist_sold_by_distributors or product.type != 'product':
                raise ValidationError(_('%s is not a storable product sold by distributors.', product.display_name))
            if float_compare(line.quantity, 0.0, precision_rounding=product.uom_id.rounding) <= 0:
                raise ValidationError(_('The quantity of %s must be greater than zero.', product.display_name))
            if line.packaging_id and line.packaging_id.product_id != product:
                raise ValidationError(_('The packaging %s does not belong to %s.', line.packaging_id.name, product.display_name))
