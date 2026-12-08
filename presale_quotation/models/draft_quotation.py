# -*- coding: utf-8 -*-
from datetime import timedelta

from odoo import api, fields, models, _
from odoo.exceptions import ValidationError
from odoo.tools import is_html_empty


class DraftQuotation(models.Model):
    """Equivalent of ``sale.order`` limited to the quotation stage: there is no
    ``state`` (every record is a draft quotation) and the lines sell
    ``x_item.variant`` records instead of ``product.product``."""
    _name = 'draft.quotation.sale.order'
    _description = "Draft Quotation"
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'quotation_date desc, id desc'
    _check_company_auto = True

    name = fields.Char(
        string="Quotation Reference",
        required=True, copy=False, readonly=True, index='trigram',
        default=lambda self: _('New'))
    company_id = fields.Many2one(
        'res.company', string="Company",
        required=True, index=True, default=lambda self: self.env.company)
    partner_id = fields.Many2one(
        'res.partner', string="Customer",
        required=True, change_default=True, index=True, tracking=1, check_company=True)
    quotation_date = fields.Datetime(
        string="Quotation Date", required=True, copy=False, default=fields.Datetime.now)
    validity_date = fields.Date(
        string="Expiration",
        compute='_compute_validity_date', store=True, readonly=False, precompute=True, copy=False,
        help="Validity date of the quotation, after this date the customer won't be able to accept it.")
    user_id = fields.Many2one(
        'res.users', string="Salesperson",
        index=True, tracking=2, default=lambda self: self.env.user,
        domain="[('share', '=', False), ('company_ids', '=', company_id)]")
    # Not tracked: tracking reads the old value's name with the user's rights,
    # and production.order is only readable by Sales users.
    production_order_id = fields.Many2one(
        'production.order', string="Production Order",
        index='btree_not_null',
        domain="[('partner_id', '=', partner_id)]")
    # Stored (not related) so that existing quotations keep their currency if
    # the currency of the company changes, like sale.order.currency_id.
    currency_id = fields.Many2one(
        'res.currency', string="Currency",
        compute='_compute_currency_id', store=True, precompute=True, ondelete='restrict')
    fiscal_position_id = fields.Many2one(
        'account.fiscal.position', string="Fiscal Position",
        compute='_compute_fiscal_position_id', store=True, readonly=False, precompute=True,
        check_company=True,
        help="Fiscal positions are used to adapt taxes for particular customers."
             " The default value comes from the customer.")
    quotation_order_line = fields.One2many(
        'draft.quotation.sale.order.line', 'order_id', string="Quotation Lines",
        copy=True, auto_join=True)
    note = fields.Html(
        string="Terms and conditions",
        compute='_compute_note', store=True, readonly=False, precompute=True)

    amount_untaxed = fields.Monetary(
        string="Untaxed Amount", store=True, compute='_compute_amounts', tracking=5)
    amount_tax = fields.Monetary(string="Taxes", store=True, compute='_compute_amounts')
    amount_total = fields.Monetary(
        string="Total", store=True, compute='_compute_amounts', tracking=4)

    # -------------------------------------------------------------------------
    # Compute methods
    # -------------------------------------------------------------------------

    @api.depends('company_id')
    def _compute_currency_id(self):
        for order in self:
            order.currency_id = order.company_id.currency_id

    @api.depends('company_id')
    def _compute_validity_date(self):
        # Same default as sale.order: Sales > Settings > Default Quotation Validity.
        today = fields.Date.context_today(self)
        for order in self:
            days = order.company_id.quotation_validity_days
            order.validity_date = today + timedelta(days) if days > 0 else False

    @api.depends('partner_id', 'company_id')
    def _compute_fiscal_position_id(self):
        cache = {}
        for order in self:
            if not order.partner_id:
                order.fiscal_position_id = False
                continue
            key = (order.company_id.id, order.partner_id.id)
            if key not in cache:
                cache[key] = self.env['account.fiscal.position'].with_company(
                    order.company_id
                )._get_fiscal_position(order.partner_id).id
            order.fiscal_position_id = cache[key]

    @api.depends('partner_id')
    def _compute_note(self):
        # Same default as sale.order: the company's terms when "Default Terms &
        # Conditions" is enabled in the Invoicing settings. Nothing is assigned
        # otherwise, so a note typed by the user is kept.
        if not self.env['ir.config_parameter'].sudo().get_param('account.use_invoice_terms'):
            return
        for order in self:
            company = order.company_id.with_context(lang=order.partner_id.lang or self.env.user.lang)
            if not is_html_empty(company.invoice_terms):
                order.note = company.invoice_terms

    @api.depends('quotation_order_line.price_subtotal', 'quotation_order_line.price_tax',
                 'quotation_order_line.price_total')
    def _compute_amounts(self):
        for order in self:
            order = order.with_company(order.company_id)
            lines = order.quotation_order_line
            if order.company_id.tax_calculation_rounding_method == 'round_globally':
                tax_results = order.env['account.tax']._compute_taxes([
                    line._convert_to_tax_base_line_dict()
                    for line in lines
                ])
                totals = tax_results['totals']
                amount_untaxed = totals.get(order.currency_id, {}).get('amount_untaxed', 0.0)
                amount_tax = totals.get(order.currency_id, {}).get('amount_tax', 0.0)
            else:
                amount_untaxed = sum(lines.mapped('price_subtotal'))
                amount_tax = sum(lines.mapped('price_tax'))

            order.amount_untaxed = amount_untaxed
            order.amount_tax = amount_tax
            order.amount_total = order.amount_untaxed + order.amount_tax

    # -------------------------------------------------------------------------
    # Onchange & constraints
    # -------------------------------------------------------------------------

    # production.order is only readable by Sales users while quotations are open
    # to every internal user: its customer is read with sudo() below.

    @api.onchange('partner_id')
    def _onchange_partner_id_production_order(self):
        if self.production_order_id.sudo().partner_id != self.partner_id:
            self.production_order_id = False

    @api.constrains('partner_id', 'production_order_id')
    def _check_production_order_partner(self):
        for order in self:
            production_order = order.production_order_id.sudo()
            if production_order and production_order.partner_id != order.partner_id:
                raise ValidationError(_(
                    "The production order %(order)s belongs to %(po_partner)s, not to the customer"
                    " %(partner)s of the quotation %(quotation)s.",
                    order=production_order.display_name,
                    po_partner=production_order.partner_id.display_name or _("no customer"),
                    partner=order.partner_id.display_name,
                    quotation=order.name))

    # -------------------------------------------------------------------------
    # CRUD
    # -------------------------------------------------------------------------

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', _("New")) == _("New"):
                seq_date = fields.Datetime.context_timestamp(
                    self, fields.Datetime.to_datetime(vals['quotation_date'])
                ) if vals.get('quotation_date') else None
                vals['name'] = self.env['ir.sequence'].with_company(vals.get('company_id')).next_by_code(
                    'draft.quotation.sale.order', sequence_date=seq_date) or _("New")
        return super().create(vals_list)


class DraftQuotationLine(models.Model):
    """Equivalent of ``sale.order.line``, selling an ``x_item.variant``."""
    _name = 'draft.quotation.sale.order.line'
    _description = "Draft Quotation Line"
    _order = 'order_id, sequence, id'
    _check_company_auto = True

    order_id = fields.Many2one(
        'draft.quotation.sale.order', string="Quotation Reference",
        required=True, ondelete='cascade', index=True, copy=False)
    sequence = fields.Integer(string="Sequence", default=10)

    # Order-related fields
    company_id = fields.Many2one(
        related='order_id.company_id', store=True, index=True, precompute=True)
    currency_id = fields.Many2one(
        related='order_id.currency_id', depends=['order_id.currency_id'],
        store=True, precompute=True)
    order_partner_id = fields.Many2one(
        related='order_id.partner_id', string="Customer", store=True, index=True, precompute=True)

    x_product_id = fields.Many2one(
        'x_item.variant', string="Item",
        required=True, change_default=True, index=True, ondelete='restrict', check_company=True,
        domain="[('active', '=', True)]")
    name = fields.Text(
        string="Description",
        compute='_compute_name', store=True, readonly=False, required=True, precompute=True)
    product_uom_qty = fields.Float(
        string="Quantity", digits='Item Unit of Measure', default=1.0, required=True)
    product_uom = fields.Many2one(
        'uom.uom', string="Unit of Measure",
        compute='_compute_product_uom', store=True, readonly=False, precompute=True,
        required=True, ondelete='restrict',
        domain="[('category_id', '=', product_uom_category_id)]")
    product_uom_category_id = fields.Many2one(related='x_product_id.uom_id.category_id')

    # Pricing fields
    tax_id = fields.Many2many(
        'account.tax',
        relation='draft_quotation_line_tax_rel', column1='line_id', column2='tax_id',
        string="Taxes",
        compute='_compute_tax_id', store=True, readonly=False, precompute=True,
        context={'active_test': False}, check_company=True,
        domain="[('type_tax_use', '=', 'sale')]")
    # No `default`: a default would be put in the create values and prevent the
    # precompute, so lines created by code would never get the item price.
    price_unit = fields.Float(
        string="Unit Price", digits='Item Price',
        compute='_compute_price_unit', store=True, readonly=False, required=True, precompute=True)
    discount = fields.Float(string="Discount (%)", digits='Discount', default=0.0)
    price_subtotal = fields.Monetary(
        string="Subtotal", compute='_compute_amount', store=True, precompute=True)
    price_tax = fields.Monetary(
        string="Total Tax", compute='_compute_amount', store=True, precompute=True)
    price_total = fields.Monetary(
        string="Total", compute='_compute_amount', store=True, precompute=True)

    # -------------------------------------------------------------------------
    # Compute methods
    # -------------------------------------------------------------------------

    @api.depends('x_product_id')
    def _compute_name(self):
        for line in self:
            if not line.x_product_id:
                continue
            # Described in the customer's language, like sale.order.line.
            lang = line.order_id.partner_id.lang or self.env.lang
            variant = line.x_product_id.with_context(lang=lang)
            name = variant.display_name
            if variant.description_sale:
                name += '\n' + variant.description_sale
            line.name = name

    @api.depends('x_product_id')
    def _compute_product_uom(self):
        for line in self:
            if not line.product_uom or line.x_product_id.uom_id != line.product_uom:
                line.product_uom = line.x_product_id.uom_id

    @api.depends('x_product_id', 'company_id', 'order_id.fiscal_position_id')
    def _compute_tax_id(self):
        # Items have no taxes of their own (product.template.taxes_id has no
        # equivalent on x_item.template): start from the company's default
        # sales tax and map it through the fiscal position of the quotation.
        cached_taxes = {}
        for line in self:
            taxes = line.company_id.account_sale_tax_id
            if not line.x_product_id or not taxes:
                line.tax_id = False
                continue
            fiscal_position = line.order_id.fiscal_position_id
            cache_key = (fiscal_position.id, taxes.id)
            if cache_key not in cached_taxes:
                cached_taxes[cache_key] = fiscal_position.map_tax(taxes)
            line.tax_id = cached_taxes[cache_key]

    @api.depends('x_product_id', 'product_uom')
    def _compute_price_unit(self):
        for line in self:
            variant = line.x_product_id
            if not variant or not line.product_uom:
                line.price_unit = 0.0
                continue
            # lst_price = sales price of the template + extra prices of the
            # variant values, in the item UoM and the item currency.
            price = variant.uom_id._compute_price(variant.lst_price, line.product_uom)
            order = line.order_id
            if order.currency_id and variant.currency_id and variant.currency_id != order.currency_id:
                price = variant.currency_id._convert(
                    price, order.currency_id,
                    order.company_id or self.env.company,
                    fields.Date.to_date(order.quotation_date) or fields.Date.context_today(line))
            line.price_unit = price

    @api.depends('product_uom_qty', 'discount', 'price_unit', 'tax_id', 'currency_id')
    def _compute_amount(self):
        for line in self:
            tax_results = self.env['account.tax'].with_company(line.company_id)._compute_taxes([
                line._convert_to_tax_base_line_dict()
            ])
            totals = list(tax_results['totals'].values())[0]
            amount_untaxed = totals['amount_untaxed']
            amount_tax = totals['amount_tax']

            line.update({
                'price_subtotal': amount_untaxed,
                'price_tax': amount_tax,
                'price_total': amount_untaxed + amount_tax,
            })

    def _convert_to_tax_base_line_dict(self, **kwargs):
        """Convert the line to the dictionary used by the generic taxes
        computation of account.tax (see sale.order.line).

        No ``product`` is passed: the tax engine expects a ``product.product``
        (e.g. for python-coded taxes) and ``x_item.variant`` is not one.
        """
        self.ensure_one()
        return self.env['account.tax']._convert_to_tax_base_line_dict(
            self,
            partner=self.order_id.partner_id,
            currency=self.order_id.currency_id,
            taxes=self.tax_id,
            price_unit=self.price_unit,
            quantity=self.product_uom_qty,
            discount=self.discount,
            price_subtotal=self.price_subtotal,
            **kwargs,
        )

    # -------------------------------------------------------------------------
    # Constraints
    # -------------------------------------------------------------------------

    @api.constrains('x_product_id', 'product_uom')
    def _check_uom_category(self):
        for line in self:
            if line.product_uom.category_id != line.x_product_id.uom_id.category_id:
                raise ValidationError(_(
                    "The unit of measure %(uom)s of the line %(item)s must be in the same category"
                    " as the unit of measure of the item (%(item_uom)s).",
                    uom=line.product_uom.display_name,
                    item=line.x_product_id.display_name,
                    item_uom=line.x_product_id.uom_id.display_name))
