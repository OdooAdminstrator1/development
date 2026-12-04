"""Step 4 (assignment 17): pre-invoices (M-15/M-16) and collections (M-17).

Creation happens only through the sync services ``_dist_create_from_sync`` (INT-API-12/14, SM-03-T01,
SM-05-T01). They are STAGED: no production caller exists until the API system effects (ISSUE-01)
and cross-distributor collection (ISSUE-02) are decided, so the distributor's CR rights of Part 08
are installed but every create outside the services is refused (FR-SAL-01, FR-COL-01). Collections
are limited to the collecting distributor's own pre-invoices until ISSUE-02 is decided.

Stock formula (RPT-02, decided in assignment 17): available-for-sale = on hand in the van −
Σ base quantities of non-cancelled pre-invoice lines of the van's distributor-days whose ``sold``
transfer is not done (a day without one counts as not done). After the ``sold`` transfer is done
the goods are physically at the Delivery location; a cancellation then creates a draft
``sold_reverse`` transfer, and the stock becomes sellable again only when that transfer is
validated back into the van.
"""
import base64
import secrets
from collections import defaultdict

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import float_compare, float_is_zero

from .dist_common import _SYSTEM_TOKEN, dist_lock_wait, dist_state_label

ADM = 'dist_van_sales.group_dist_admin'
SUP = 'dist_van_sales.group_dist_supervisor'


class DistSyncError(UserError):
    """A refused sync item; ``code`` is the INT-API error code (Part 11)."""

    def __init__(self, code, message, field=None):
        self.code = code
        self.field = field              # INT-API-16 ``error_field`` (DEC-117): the item field the refusal is about
        super().__init__('%s: %s' % (code, message))


class DistPreInvoice(models.Model):
    """M-15 Retailer pre-invoice (FR-SAL-01…07, SM-03, SM-04)."""
    _name = 'dist.pre.invoice'
    _inherit = ['mail.thread', 'mail.activity.mixin', 'dist.protected.mixin']
    _description = 'Pre-invoice'
    _order = 'date_sale desc, id desc'

    name = fields.Char(required=True, readonly=True, copy=False, default='/')
    client_uuid = fields.Char(required=True, readonly=True, copy=False, index=True)
    distributor_day_id = fields.Many2one('dist.distributor.day', required=True, readonly=True, index=True, ondelete='restrict')
    distributor_id = fields.Many2one(related='distributor_day_id.distributor_id', store=True, index=True)
    business_day_id = fields.Many2one(related='distributor_day_id.business_day_id', store=True, index=True)
    # NFR-PER-04: fields used in record rules and frequent filters are indexed.
    warehouse_id = fields.Many2one(related='distributor_day_id.warehouse_id', store=True, index=True)
    vehicle_id = fields.Many2one(related='distributor_day_id.vehicle_id', store=True, index=True)
    retailer_id = fields.Many2one('dist.retailer', required=True, readonly=True, index=True, ondelete='restrict')
    region_id = fields.Many2one('dist.region', required=True, readonly=True)
    date_sale = fields.Datetime(required=True, readonly=True)
    synced_on = fields.Datetime(required=True, readonly=True)
    line_ids = fields.One2many('dist.pre.invoice.line', 'pre_invoice_id', readonly=True)
    collection_ids = fields.One2many('dist.collection', 'pre_invoice_id', readonly=True)
    currency_id = fields.Many2one('res.currency', required=True, readonly=True)
    amount_total = fields.Monetary(compute='_compute_amounts', store=True)
    amount_untaxed = fields.Monetary(compute='_compute_amounts', store=True)
    amount_paid_at_sale = fields.Monetary(readonly=True, required=True, default=0.0)   # M-15: Req Yes
    amount_collected = fields.Monetary(compute='_compute_due', store=True)
    amount_due = fields.Monetary(compute='_compute_due', store=True)
    state = fields.Selection([('draft', 'Draft'), ('synced', 'Synced'), ('registered', 'Registered'),
                              ('cancelled', 'Cancelled')], required=True, default='synced', readonly=True,
                             tracking=True, index=True)
    payment_state = fields.Selection([('not_paid', 'Not paid'), ('partial', 'Partially paid'), ('paid', 'Paid')],
                                     compute='_compute_due', store=True)
    receipt_number = fields.Char(readonly=True)
    latitude = fields.Float(readonly=True, digits=(10, 7))
    longitude = fields.Float(readonly=True, digits=(10, 7))
    gps_accuracy = fields.Float(readonly=True)
    cancel_reason_id = fields.Many2one('dist.cancel.reason', readonly=True)
    cancel_note = fields.Text(readonly=True)
    cancelled_by_type = fields.Selection([('distributor', 'Distributor'), ('supervisor', 'Supervisor')], readonly=True)
    cancelled_on = fields.Datetime(readonly=True)
    cancelled_by_id = fields.Many2one('res.users', readonly=True)
    price_mismatch = fields.Boolean(readonly=True)
    company_id = fields.Many2one('res.company', required=True, readonly=True, index=True)

    # DEC-112: the only identifier another distributor ever sees for this sale (random, never derived from the
    # number, the seller or the record id)
    dist_debt_ref = fields.Char('Debt reference', readonly=True, copy=False, index=True)
    # DEC-113 (D-08): the app's cancellation action UUID, written only by SE-29
    cancel_client_uuid = fields.Char('Cancellation action UUID', readonly=True, copy=False, index=True)

    _sql_constraints = [
        ('client_uuid_uniq', 'unique(client_uuid)', 'A pre-invoice with this client UUID already exists.'),
        ('dist_debt_ref_uniq', 'unique(dist_debt_ref)', 'This debt reference already exists.'),
        ('cancel_client_uuid_uniq', 'unique(cancel_client_uuid)', 'This cancellation was already received.'),
        ('paid_at_sale_positive', 'CHECK(amount_paid_at_sale >= 0)', 'The amount paid at sale cannot be negative.'),
    ]

    # ------------------------------------------------------------------ computes (FR-SAL-03, SM-04)
    @api.depends('line_ids.price_subtotal', 'company_id.dist_sales_tax_id')
    def _compute_amounts(self):
        for inv in self:
            total = sum(inv.line_ids.mapped('price_subtotal'))
            inv.amount_total = total
            tax = inv.company_id.dist_sales_tax_id   # SET-G-06 (F-S4-01: the SRS text says SET-G-07)
            inv.amount_untaxed = tax.compute_all(total, currency=inv.currency_id)['total_excluded'] if tax else total

    # FR-COL-02: a synced collection reduces the amount due at once; BR-15: a partial payment leaves a due collected
    # on later Business Days.
    @api.depends('amount_total', 'amount_paid_at_sale', 'collection_ids.amount', 'collection_ids.state')
    def _compute_due(self):
        for inv in self:
            collected = sum(inv.collection_ids.filtered(lambda c: c.state != 'cancelled').mapped('amount'))
            inv.amount_collected = collected
            inv.amount_due = inv.amount_total - inv.amount_paid_at_sale - collected
            paid = inv.amount_paid_at_sale + collected
            if inv.currency_id.is_zero(paid):
                inv.payment_state = 'not_paid'
            elif inv.currency_id.compare_amounts(paid, inv.amount_total) >= 0:
                inv.payment_state = 'paid'
            else:
                inv.payment_state = 'partial'

    # ------------------------------------------------------------------ protection (FR-SAL-01/02)
    @api.model_create_multi
    def create(self, vals_list):
        if not self._dist_is_system():
            raise UserError(_('Pre-invoices are created only by the app synchronisation.'))
        for vals in vals_list:
            vals.setdefault('dist_debt_ref', self._dist_new_debt_ref())
        return super().create(vals_list)

    @api.model
    def _dist_new_debt_ref(self):
        """DEC-112 opaque reference: ``REF-`` and 12 random base32 characters (60 bits)."""
        return 'REF-' + base64.b32encode(secrets.token_bytes(10)).decode()[:12]

    @api.model
    def _dist_init_debt_refs(self):
        """Install/upgrade (module data, superuser of the update): give existing pre-invoices their DEC-112
        reference. Nothing else is written."""
        for invoice in self.search([('dist_debt_ref', '=', False)]):
            invoice._dist_system().write({'dist_debt_ref': self._dist_new_debt_ref()})
        return True

    @api.model
    def _dist_se32_debt_lookup(self, day, debt_ref=None):
        """SE-32 ``api.debt_lookup`` for a collection on ``day`` (DEC-112): see ``_dist_se32_debts``."""
        day.ensure_one()
        return self._dist_se32_debts(day.distributor_id, day.company_id, debt_ref=debt_ref)

    @api.model
    def _dist_se32_debts(self, distributor, company, debt_ref=None, after_ref=None, refs=None, limit=None):
        """SE-32 ``api.debt_lookup`` (DEC-112, DEC-113). Checked first, in the caller's environment: the retailers
        ``distributor`` may see (RR-03: his region, or his own proposal To approve; archived ones included,
        FR-RET-08) in ``company``. Then the narrow elevated read: another distributor's non-cancelled pre-invoices of
        those retailers with an amount due, same company, optionally after ``after_ref`` (membership keyset), within
        ``refs`` (details) or equal to ``debt_ref`` (collection). Returns only the DEC-112 fields (reference, retailer
        under which the debt is listed, sale date, currency, amount due) — never the total, seller, number, id or
        client UUID. With ``debt_ref`` the internal ids needed by the collection service are added under
        ``_internal``; they are never part of an API answer."""
        retailers = self.env['dist.retailer'].with_context(active_test=False).search([
            ('company_id', 'in', (company.id, False)),
            '|', ('region_id', '=', distributor.region_id.id),
            '&', ('created_by_distributor_id', '=', distributor.id), ('approval_state', '=', 'to_approve')])
        domain = [('retailer_id', 'in', retailers.ids), ('company_id', '=', company.id),
                  ('distributor_id', '!=', distributor.id), ('state', '!=', 'cancelled'), ('amount_due', '>', 0)]
        if debt_ref:
            domain.append(('dist_debt_ref', '=', debt_ref))
        if after_ref:
            domain.append(('dist_debt_ref', '>', after_ref))
        if refs is not None:
            domain.append(('dist_debt_ref', 'in', list(refs)))
        found = self.sudo().search(domain, order='dist_debt_ref', limit=limit)   # SE-32 (DEC-112): only the fields read below
        result = []
        for invoice in found:
            row = {'ref': invoice.dist_debt_ref, 'retailer_id': invoice.retailer_id.id,
                   'sale_date': fields.Date.to_string(fields.Datetime.context_timestamp(self, invoice.date_sale).date()),
                   'currency': invoice.currency_id.name, 'amount_due': invoice.amount_due}
            if debt_ref:
                row['_internal'] = {'pre_invoice_id': invoice.id, 'currency_id': invoice.currency_id.id}
            result.append(row)
        return result

    # FR-SAL-02: pre-invoice header and lines are read-only in the backend except cancellation by W-04.
    def write(self, vals):
        if not self._dist_is_system() and set(vals) - {'message_follower_ids', 'activity_ids'}:
            raise UserError(_('Pre-invoices are read-only; use "Cancel" to cancel one.'))
        return super().write(vals)

    def unlink(self):
        raise UserError(_('Pre-invoices cannot be deleted.'))

    # ------------------------------------------------------------------ sync service (STAGED)
    @api.model
    def _dist_find_duplicate(self, model, day, client_uuid):
        """INT-API-16: an item whose ``client_uuid`` exists returns that record — only when it belongs
        to the same distributor; another distributor's record is never revealed (``NOT_FOUND``)."""
        existing = self.env[model].search([('client_uuid', '=', client_uuid)], limit=1)
        if existing and existing.distributor_id != day.distributor_id:
            raise DistSyncError('NOT_FOUND', _('The item cannot be accepted.'))
        return existing

    @api.model
    def _dist_check_retailer(self, day, retailer):
        """Visible (company, the distributor's region), active and approved — or this distributor's
        own retailer still To approve (INT-API-12)."""
        own_proposal = retailer.approval_state == 'to_approve' and retailer.created_by_distributor_id == day.distributor_id
        if not retailer.exists() or not retailer.active or retailer.company_id != day.company_id \
                or retailer.region_id != day.distributor_id.region_id \
                or not (retailer.approval_state == 'approved' or own_proposal):
            raise DistSyncError('RETAILER_NOT_ALLOWED', _('The retailer is not available for this distributor.'))

    @api.model
    def _dist_create_from_sync(self, day, vals):
        """SM-03-T01 / INT-API-12 server rules, for a caller that already acts for ``day``'s
        distributor (ISSUE-01 decides who that caller is). Order of the SRS validations after the
        vehicle → day locks (DEC-105): duplicate (own only) → BD open (``DAY_NOT_OPEN``) → day open
        (``DAY_LOCKED``) → retailer (``RETAILER_NOT_ALLOWED``) → ≥ 1 line, qty > 0, price ≥ 0 and with no more
        decimals than the currency (``INVALID_LINE``, DEC-117 P-115-02) → products (``PRODUCT_NOT_ALLOWED``) → packaging (``INVALID_PACKAGING``) →
        RPT-02 stock (``INSUFFICIENT_VAN_STOCK``, skipped for an item sent as ``cancelled``) →
        0 ≤ paid ≤ total (``INVALID_PAYMENT``) → price mismatch flag. A price is never rounded silently; line amounts
        and the payment bound are rounded to the currency; the item is created ``synced`` (or ``cancelled`` with its reason, SM-03-T02)."""
        day.ensure_one()
        day.vehicle_id._dist_lock_van()
        day._dist_lock_versioned()
        existing = self._dist_find_duplicate('dist.pre.invoice', day, vals['client_uuid'])
        if existing:
            return existing.with_env(self.env)                 # BR-11 duplicate
        if day.business_day_id.state != 'open':
            raise DistSyncError('DAY_NOT_OPEN', _('The Business Day is not open.'))
        if day.state != 'open':
            raise DistSyncError('DAY_LOCKED', _('The distributor-day %s no longer accepts transactions.', day.name))
        retailer = self.env['dist.retailer'].browse(vals['retailer_id'])
        self._dist_check_retailer(day, retailer)
        company = day.company_id
        pricelist = company.dist_pricelist_id.sudo()   # SEC-R4 price data
        currency = pricelist.currency_id or company.currency_id
        raw_lines = vals.get('lines') or []
        if not raw_lines:
            raise DistSyncError('INVALID_LINE', _('A pre-invoice needs at least one line.'), field='lines')
        for index, raw in enumerate(raw_lines):
            # NFR-USE-02: a line refusal names the line (1-based) and ``error_field`` the field (0-based, DEC-117)
            if raw.get('qty_entered', 0) <= 0:
                raise DistSyncError('INVALID_LINE', _('Line %s: the quantity must be positive.', index + 1),
                                    field='lines[%s].qty_entered' % index)
            if raw.get('price_unit_base', 0) < 0:
                raise DistSyncError('INVALID_LINE', _('Line %s: the price must not be negative.', index + 1),
                                    field='lines[%s].price_unit_base' % index)
            # DEC-117 P-115-02 (INT-API-12): a price must be a multiple of the currency rounding; it is refused, never
            # rounded (the catalog price is already rounded to the currency, INT-API-08)
            if float_compare(raw['price_unit_base'], currency.round(raw['price_unit_base']), precision_digits=9):
                raise DistSyncError('INVALID_LINE', _('Line %(line)s: the price %(price)s has more decimals than the currency '
                                                      '%(currency)s allows (%(digits)s).', line=index + 1,
                                                      price=raw['price_unit_base'], currency=currency.name,
                                                      digits=currency.decimal_places),
                                    field='lines[%s].price_unit_base' % index)
        # SEC-R4 / INT-API-08: product, price and packaging data are read with the documented elevation
        Product = self.env['product.product'].sudo().with_context(active_test=False)
        products = Product.browse([r['product_id'] for r in raw_lines])
        existing = products.exists()                   # NFR-PER-05: one query for all the lines
        for index, product in enumerate(products):
            if product not in existing or not product.active or not product.dist_sold_by_distributors or not product.sale_ok \
                    or product.type != 'product' or product.company_id not in (company, self.env['res.company']):
                # the product is named by the id the app sent only: its name may be outside the catalog (SEC-R4)
                raise DistSyncError('PRODUCT_NOT_ALLOWED', _('Line %(line)s: the product %(product)s is not in the '
                                                             'distribution catalog.', line=index + 1, product=product.id),
                                    field='lines[%s].product_id' % index)
        lines, need, mismatch = [], defaultdict(float), False
        # INT-ODOO-06: the base unit price is the pricelist price of 1.0 product UoM at the sale date. One call for
        # all the sale's products (NFR-PER-05): without ``uom`` Odoo prices each product in its own UoM, as before.
        prices = pricelist._compute_price_rule(products, 1.0, date=vals['date_sale']) if pricelist else {}
        for index, raw in enumerate(raw_lines):
            product = Product.browse(raw['product_id'])
            packaging = self.env['product.packaging'].sudo().browse(raw.get('packaging_id') or [])
            if packaging and packaging.product_id != product:
                raise DistSyncError('INVALID_PACKAGING', _('Line %(line)s: the packaging does not belong to %(product)s.',
                                                           line=index + 1, product=product.display_name),
                                    field='lines[%s].packaging_id' % index)
            qty_base = raw['qty_entered'] * (packaging.qty if packaging else 1.0)
            need[product] += qty_base
            price = prices[product.id][0] if pricelist else raw['price_unit_base']
            if currency.compare_amounts(price, raw['price_unit_base']):
                mismatch = True                                # FR-SAL-05 / BR-33: flag only
            lines.append((0, 0, {'product_id': product.id, 'packaging_id': packaging.id, 'qty_entered': raw['qty_entered'],
                                 'price_unit_base': raw['price_unit_base']}))
        cancelled = vals.get('cancelled')
        if not cancelled:
            available = day.vehicle_id.sudo()._dist_available_for_sale()   # SEC-R4 stock data of this van
            available = {p.id: q for p, q in available.items()}
            for product, qty in need.items():
                # INT-ODOO-09 / NFR-L10N-03: amounts rounded with the currency rounding.
                if float_compare(qty, available.get(product.id, 0.0), precision_rounding=product.uom_id.rounding) > 0:
                    raise DistSyncError('INSUFFICIENT_VAN_STOCK', _('Not enough %s in the van.', product.display_name))
        paid = currency.round(vals.get('amount_paid_at_sale') or 0.0)
        total = currency.round(sum(currency.round(l[2]['qty_entered'] * (self.env['product.packaging'].sudo().browse(
            l[2]['packaging_id']).qty or 1.0) * l[2]['price_unit_base']) for l in lines))
        if currency.compare_amounts(paid, 0.0) < 0 or currency.compare_amounts(paid, total) > 0:
            raise DistSyncError('INVALID_PAYMENT', _('The amount paid at sale %(paid)s must be between 0 and the total '
                                                     '%(total)s.', paid=paid, total=total), field='amount_paid_at_sale')
        reason = self.env['dist.cancel.reason']
        if cancelled:
            reason = self.env['dist.cancel.reason'].browse(cancelled.get('reason_id'))
            if not reason.exists() or not reason.active or reason.company_id not in (company, self.env['res.company']):
                raise DistSyncError('INVALID_REASON', _('Choose an active cancellation reason.'))
        sequence = self.env['ir.sequence'].sudo().with_company(company).next_by_code('dist.pre.invoice')   # SE-30
        name = 'PI/%s/%s/%s' % (day.distributor_id.code, fields.Date.context_today(self).year, sequence)
        values = {
            'name': name, 'client_uuid': vals['client_uuid'], 'distributor_day_id': day.id, 'retailer_id': retailer.id,
            'region_id': retailer.region_id.id, 'date_sale': vals['date_sale'], 'synced_on': fields.Datetime.now(),
            'currency_id': currency.id, 'amount_paid_at_sale': paid,
            'receipt_number': vals.get('receipt_number'), 'latitude': vals.get('lat'), 'longitude': vals.get('lng'),
            'gps_accuracy': vals.get('gps_accuracy'), 'price_mismatch': mismatch, 'company_id': company.id,
            'line_ids': lines, 'state': 'cancelled' if cancelled else 'synced'}
        if cancelled:                                          # SM-03-T02: stored directly as cancelled
            values.update({'cancel_reason_id': reason.id, 'cancel_note': cancelled.get('note'), 'cancelled_by_type': 'distributor',
                           'cancelled_on': fields.Datetime.now(), 'cancelled_by_id': self.env.uid})
        record = self._dist_system().create(values)
        return record.with_env(self.env)   # the system marker never leaves this method

    # ------------------------------------------------------------------ cancellation (W-04, SM-03-T05/T06)
    def action_open_cancel(self):
        self.ensure_one()
        self._dist_check_groups(SUP, ADM, message=_('Only a Supervisor or a Distribution Admin can cancel a pre-invoice.'))
        return {'type': 'ir.actions.act_window', 'res_model': 'dist.pre.invoice.cancel.wizard', 'view_mode': 'form',
                'target': 'new', 'name': _('Cancel pre-invoice'), 'context': {'default_pre_invoice_id': self.id}}

    # FR-SAL-07 / SM-03-T06: cancellation adjusts or reverses the sold transfer and recomputes the day.
    def _dist_cancel(self, reason, note, by_type):
        """SM-03-T05/T06 effects, after the caller's rights. Locks vehicle → day → pre-invoice.
        * ``sold`` transfer not done (or none): its demand is reduced (zero moves cancelled, the
          transfer cancelled when nothing is left); the units count as available again at once,
          because they never left the van.
        * ``sold`` transfer done: a draft ``sold_reverse`` (Delivery → van) is created for the
          cancelled quantities and Stock done is reset (SDD-11); the units become available only
          when the keeper validates that transfer back into the van."""
        self.ensure_one()
        day = self.distributor_day_id
        day.vehicle_id._dist_lock_van()
        day._dist_lock_versioned()
        dist_lock_wait(self.env.cr)
        self.env.cr.execute('SELECT id FROM dist_pre_invoice WHERE id = %s FOR UPDATE', [self.id])
        self.invalidate_recordset()
        if self.state not in ('synced', 'registered'):
            raise DistSyncError('NOT_FOUND', _('Pre-invoice %s cannot be cancelled in state %s.', self.name, self.state))
        if day.state == 'posted':                                   # BR-22 / FR-SAL-06
            raise UserError(_('The distributor-day %s is posted; use a correction document.', day.name))
        if by_type == 'distributor' and day.state != 'open':
            raise DistSyncError('DAY_LOCKED', _('The distributor-day %s no longer accepts transactions.', day.name))
        # BR-40: refused while the pre-invoice has a non-cancelled collection.
        if not self.currency_id.is_zero(self.amount_collected):     # SM-03-T05 guard
            raise DistSyncError('HAS_COLLECTIONS', _('Pre-invoice %s has collections; cancel them first.', self.name))
        if not reason or not reason.active or reason.company_id not in (self.company_id, self.env['res.company']):
            raise DistSyncError('INVALID_REASON', _('Choose an active cancellation reason.'))
        quantities = defaultdict(float)
        for line in self.line_ids:
            quantities[line.product_id] += line.qty_base
        self._dist_system().write({'state': 'cancelled', 'cancel_reason_id': reason.id, 'cancel_note': note,
                                   'cancelled_by_type': by_type, 'cancelled_on': fields.Datetime.now(),
                                   'cancelled_by_id': self.env.uid})
        sold = day._dist_sold_picking()
        if sold and sold.state == 'done':
            day._dist_create_sold_reverse(quantities, self)
            if day.stock_done:
                day._dist_reset_stock_done()
        elif sold:
            day._dist_reduce_sold(quantities)
        day._dist_recompute_state(_('pre-invoice %s cancelled') % self.name)   # SM-03-T05/T06, FR-CSH-07
        return True


class DistPreInvoiceLine(models.Model):
    """M-16 pre-invoice line (SDD-05)."""
    _name = 'dist.pre.invoice.line'
    _description = 'Pre-invoice line'
    _order = 'pre_invoice_id, sequence, id'

    pre_invoice_id = fields.Many2one('dist.pre.invoice', required=True, ondelete='cascade', index=True, readonly=True)
    sequence = fields.Integer(default=10, readonly=True)
    product_id = fields.Many2one('product.product', required=True, readonly=True)
    packaging_id = fields.Many2one('product.packaging', readonly=True)
    qty_entered = fields.Float(required=True, readonly=True, digits='Product Unit of Measure')
    qty_base = fields.Float(compute='_compute_qty_base', store=True, digits='Product Unit of Measure')
    uom_id = fields.Many2one(related='product_id.uom_id')
    currency_id = fields.Many2one(related='pre_invoice_id.currency_id')
    # FLD-01: the line price is read-only for everyone.
    price_unit_base = fields.Monetary(required=True, readonly=True)
    price_unit_entered = fields.Monetary(compute='_compute_qty_base')
    price_subtotal = fields.Monetary(compute='_compute_qty_base', store=True)
    company_id = fields.Many2one(related='pre_invoice_id.company_id', store=True, index=True)
    warehouse_id = fields.Many2one(related='pre_invoice_id.warehouse_id', store=True, index=True)

    @api.depends('qty_entered', 'packaging_id.qty', 'price_unit_base', 'pre_invoice_id.currency_id')
    def _compute_qty_base(self):
        for line in self:
            factor = line.packaging_id.qty if line.packaging_id else 1.0
            line.qty_base = line.qty_entered * factor
            line.price_unit_entered = line.price_unit_base * factor
            line.price_subtotal = line.currency_id.round(line.qty_base * line.price_unit_base) if line.currency_id \
                else line.qty_base * line.price_unit_base

    @api.model_create_multi
    def create(self, vals_list):
        if not (self.env.su or self.env.context.get('dist_system_write') is _SYSTEM_TOKEN):
            raise UserError(_('Pre-invoice lines are created only by the app synchronisation.'))
        return super().create(vals_list)

    def write(self, vals):
        if not (self.env.su or self.env.context.get('dist_system_write') is _SYSTEM_TOKEN):
            raise UserError(_('Pre-invoice lines are read-only.'))
        return super().write(vals)

    def unlink(self):
        if not self.env.su:
            raise UserError(_('Pre-invoice lines cannot be deleted.'))
        return super().unlink()


class DistCollection(models.Model):
    """M-17 later collection (FR-COL-01/02/06, SM-05)."""
    _name = 'dist.collection'
    _inherit = ['mail.thread', 'mail.activity.mixin', 'dist.protected.mixin']
    _description = 'Collection'
    _order = 'date_collected desc, id desc'

    name = fields.Char(required=True, readonly=True, copy=False, default='/')
    client_uuid = fields.Char(required=True, readonly=True, copy=False, index=True)
    distributor_day_id = fields.Many2one('dist.distributor.day', required=True, readonly=True, index=True, ondelete='restrict')
    distributor_id = fields.Many2one(related='distributor_day_id.distributor_id', store=True, index=True)
    business_day_id = fields.Many2one(related='distributor_day_id.business_day_id', store=True, index=True)
    warehouse_id = fields.Many2one(related='distributor_day_id.warehouse_id', store=True, index=True)
    pre_invoice_id = fields.Many2one('dist.pre.invoice', required=True, readonly=True, index=True, ondelete='restrict')
    retailer_id = fields.Many2one(related='pre_invoice_id.retailer_id', store=True, index=True)
    original_business_day_id = fields.Many2one(related='pre_invoice_id.business_day_id', store=True, string='Original Business Day')
    currency_id = fields.Many2one('res.currency', required=True, readonly=True)
    amount = fields.Monetary(required=True, readonly=True)
    date_collected = fields.Datetime(required=True, readonly=True)
    latitude = fields.Float(readonly=True, digits=(10, 7))
    longitude = fields.Float(readonly=True, digits=(10, 7))
    gps_accuracy = fields.Float(readonly=True)
    state = fields.Selection([('synced', 'Synced'), ('registered', 'Registered'), ('cancelled', 'Cancelled')],
                             required=True, default='synced', readonly=True, tracking=True, index=True)
    cancel_reason_id = fields.Many2one('dist.cancel.reason', readonly=True)
    cancel_note = fields.Text(readonly=True)
    cancelled_by_id = fields.Many2one('res.users', readonly=True)
    cancelled_on = fields.Datetime(readonly=True)
    company_id = fields.Many2one('res.company', required=True, readonly=True, index=True)
    # M-17 authoritative posted link: set and cleared only by SE-20 (DEC-109); the draft selection is X-21
    payment_id = fields.Many2one('account.payment', string='Registered on', readonly=True, index=True, copy=False)
    # DEC-113 P-09: the opaque reference of the collected pre-invoice, so /my_documents never needs another seller's id
    pre_invoice_ref = fields.Char(related='pre_invoice_id.dist_debt_ref', store=True, string='Pre-invoice reference')

    _sql_constraints = [
        ('client_uuid_uniq', 'unique(client_uuid)', 'A collection with this client UUID already exists.'),
        ('amount_positive', 'CHECK(amount > 0)', 'A collection amount must be positive.'),
    ]

    @api.model_create_multi
    def create(self, vals_list):
        if not self._dist_is_system():
            raise UserError(_('Collections are created only by the app synchronisation.'))
        return super().create(vals_list)

    def write(self, vals):
        if not self._dist_is_system() and set(vals) - {'message_follower_ids', 'activity_ids'}:
            raise UserError(_('Collections are read-only; use "Cancel" to cancel one.'))
        return super().write(vals)

    def unlink(self):
        raise UserError(_('Collections cannot be deleted.'))

    @api.model
    def _dist_create_from_sync(self, day, vals):
        """SM-05-T01 / INT-API-14 (STAGED). Own pre-invoices by ``pre_invoice_id``; another seller's open debt by
        its DEC-112 ``debt_ref`` (SE-32), collected on this collector's own Open day. The
        pre-invoice row is locked before its amount due is read; a concurrent collection that
        committed first has updated that row, so the later one fails with 40001 and is retried
        against the fresh amount due."""
        day.ensure_one()
        day._dist_lock_versioned()
        existing = self.env['dist.pre.invoice']._dist_find_duplicate('dist.collection', day, vals['client_uuid'])
        if existing:
            return existing.with_env(self.env)
        if day.business_day_id.state != 'open':
            raise DistSyncError('DAY_NOT_OPEN', _('The Business Day is not open.'))
        if day.state != 'open':
            raise DistSyncError('DAY_LOCKED', _('The distributor-day %s no longer accepts transactions.', day.name))
        PreInvoice = self.env['dist.pre.invoice']
        if vals.get('debt_ref'):
            # DEC-112: another seller's debt, found only through SE-32 for this collector; recorded on the
            # collector's own Open day; checked again after the row lock (retailer visibility, company, due)
            facts = PreInvoice._dist_se32_debt_lookup(day, vals['debt_ref'])
            if not facts:
                raise DistSyncError('NOT_FOUND', _('This invoice is not open for collection.'))
            invoice = PreInvoice.browse(facts[0]['_internal']['pre_invoice_id'])
            dist_lock_wait(self.env.cr)
            self.env.cr.execute('SELECT id FROM dist_pre_invoice WHERE id = %s FOR UPDATE', [invoice.id])
            invoice.invalidate_recordset()
            facts = PreInvoice._dist_se32_debt_lookup(day, vals['debt_ref'])
            if not facts:
                raise DistSyncError('NOT_FOUND', _('This invoice is not open for collection.'))
            currency = self.env['res.currency'].browse(facts[0]['_internal']['currency_id'])
            due, label = facts[0]['amount_due'], vals['debt_ref']
        else:
            invoice = PreInvoice.search([('id', '=', vals['pre_invoice_id']), ('distributor_id', '=', day.distributor_id.id)])
            if not invoice:   # another seller: DEC-112 path only; nothing about it is read here
                raise DistSyncError('NOT_FOUND', _('The pre-invoice is not available for this distributor.'))
            dist_lock_wait(self.env.cr)
            self.env.cr.execute('SELECT id FROM dist_pre_invoice WHERE id = %s FOR UPDATE', [invoice.id])
            invoice.invalidate_recordset()
            if invoice.state == 'cancelled':
                raise DistSyncError('NOT_FOUND', _('The pre-invoice %s is cancelled.', invoice.name))
            currency, due, label = invoice.currency_id, invoice.amount_due, invoice.name
        amount = currency.round(vals['amount'])
        if currency.compare_amounts(amount, 0.0) <= 0 or currency.compare_amounts(amount, due) > 0:   # BR-39
            raise DistSyncError('COLLECTION_EXCEEDS_DUE', _('The amount must be positive and at most the amount due of %s.', label))
        sequence = self.env['ir.sequence'].sudo().with_company(day.company_id).next_by_code('dist.collection')   # SE-30
        name = 'COL/%s/%s/%s' % (day.distributor_id.code, fields.Date.context_today(self).year, sequence)
        record = self._dist_system().create({
            'name': name, 'client_uuid': vals['client_uuid'], 'distributor_day_id': day.id, 'pre_invoice_id': invoice.id,
            'currency_id': currency.id, 'amount': amount, 'date_collected': vals['date_collected'],
            'latitude': vals.get('lat'), 'longitude': vals.get('lng'), 'gps_accuracy': vals.get('gps_accuracy'),
            'company_id': day.company_id.id, 'state': 'synced'})
        return record.with_env(self.env)

    def action_open_cancel(self):
        self.ensure_one()
        self._dist_check_groups(SUP, ADM, message=_('Only a Supervisor or a Distribution Admin can cancel a collection.'))
        return {'type': 'ir.actions.act_window', 'res_model': 'dist.collection.cancel.wizard', 'view_mode': 'form',
                'target': 'new', 'name': _('Cancel collection'), 'context': {'default_collection_id': self.id}}

    def _dist_cancel(self, reason, note):
        """SM-05-T04 (W-08): synced collections only; the collection's Business Day must not be closed
        (FR-BD-05). Locks the pre-invoice row so the amount due is restored consistently."""
        self.ensure_one()
        self.distributor_day_id._dist_lock_versioned()    # Q-S5-12: serializes with SE-20 on the collection day
        dist_lock_wait(self.env.cr)
        self.env.cr.execute('SELECT id FROM dist_pre_invoice WHERE id = %s FOR UPDATE', [self.pre_invoice_id.id])
        self.env.cr.execute('SELECT id FROM dist_collection WHERE id = %s FOR UPDATE', [self.id])
        self.invalidate_recordset()
        if self.state != 'synced':
            raise UserError(_('Only a synced collection can be cancelled (%(collection)s is %(state)s).',
                              collection=self.name, state=dist_state_label(self)))
        if self.business_day_id.state == 'closed':
            raise UserError(_('The Business Day of %s is closed; use a correction document.', self.name))
        if not reason or not reason.active or reason.company_id not in (self.company_id, self.env['res.company']):
            raise UserError(_('Choose an active cancellation reason.'))
        self._dist_system().write({'state': 'cancelled', 'cancel_reason_id': reason.id, 'cancel_note': note,
                                   'cancelled_by_id': self.env.uid, 'cancelled_on': fields.Datetime.now()})
        return True
