import re

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from .dist_common import dist_state_label

ADM = 'dist_van_sales.group_dist_admin'
SUP = 'dist_van_sales.group_dist_supervisor'
DST = 'dist_van_sales.group_dist_distributor'


class DistRetailer(models.Model):
    """M-02 Retailer — office side (FR-RET-01/02/03/05/10, SM-07-T01/T03, FLD-02, BR-38).

    App-created retailers (FR-RET-04, SM-07-T02) need the unapproved D5 effects and come with
    Step 7; distributors have read access only (Q-04). Reject (W-05): Deactivate built; Merge waits for ISSUE-23.
    """
    _name = 'dist.retailer'
    _inherit = ['mail.thread', 'mail.activity.mixin', 'dist.protected.mixin']
    _description = 'Retailer'
    _order = 'ref'
    _rec_names_search = ['ref', 'name', 'shop_name', 'phone']
    _dist_protected_fields = ('approval_state', 'merged_into_id', 'created_by_type', 'created_by_distributor_id',
                              'client_uuid', 'approved_by_id', 'approved_on', 'ref', 'currency_id')

    # '/' until the server assigns the sequence code at creation (FR-RET-02)
    ref = fields.Char(string='Code', required=True, readonly=True, copy=False, index=True, default='/')
    name = fields.Char(string='Contact name', required=True, tracking=True)
    shop_name = fields.Char(required=True, tracking=True)
    phone = fields.Char(required=True, tracking=True)
    phone_normalized = fields.Char(compute='_compute_phone_normalized', store=True, index=True)
    duplicate_phone_ids = fields.Many2many('dist.retailer', string='Same phone', compute='_compute_duplicate_phone_ids',
                                           context={'active_test': False})
    region_id = fields.Many2one('dist.region', required=True, tracking=True, index=True, check_company=True)
    address = fields.Text(string='Address / landmark')
    latitude = fields.Float(digits=(10, 7))
    longitude = fields.Float(digits=(10, 7))
    active = fields.Boolean(default=True, tracking=True)
    approval_state = fields.Selection(
        [('to_approve', 'To approve'), ('approved', 'Approved'), ('rejected', 'Rejected')],
        required=True, default='approved', readonly=True, tracking=True, index=True)
    merged_into_id = fields.Many2one('dist.retailer', readonly=True)
    created_by_type = fields.Selection([('office', 'Office'), ('distributor', 'Distributor')],
                                       required=True, default='office', readonly=True)
    created_by_distributor_id = fields.Many2one('dist.distributor', readonly=True, index=True)
    client_uuid = fields.Char(readonly=True, copy=False, index=True)
    approved_by_id = fields.Many2one('res.users', readonly=True)
    approved_on = fields.Datetime(readonly=True)
    currency_id = fields.Many2one('res.currency', required=True, readonly=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company, index=True)
    # M-02 / FR-RET-09 (DEC-031, DEC-049): backend roles only; a distributor never reads other distributors' amounts
    pre_invoice_ids = fields.One2many('dist.pre.invoice', 'retailer_id', string='Pre-invoices', readonly=True,
                                      groups='dist_van_sales.group_dist_read')
    open_balance = fields.Monetary(compute='_compute_open_balance', store=True, string='Open balance',
                                   groups='dist_van_sales.group_dist_read',
                                   help='Σ amount due of the non-cancelled pre-invoices of this retailer.')

    _sql_constraints = [
        ('ref_company_uniq', 'unique(company_id, ref)', 'The retailer code must be unique per company.'),
        ('client_uuid_uniq', 'unique(client_uuid)', 'This app record was already received.'),
    ]

    @api.depends('pre_invoice_ids.amount_due', 'pre_invoice_ids.state')
    def _compute_open_balance(self):
        for rec in self:
            rec.open_balance = sum(rec.pre_invoice_ids.filtered(lambda p: p.state != 'cancelled').mapped('amount_due'))

    def action_open_pre_invoices(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': _('Pre-invoices'), 'res_model': 'dist.pre.invoice',
                'view_mode': 'tree,form', 'domain': [('retailer_id', '=', self.id)]}

    def action_reject(self):
        """FR-RET-06 / SM-07-T04/T05: open W-05 for a retailer waiting for approval (SUP, ADM)."""
        self._dist_check_groups(SUP, ADM, message=_('Only a Supervisor or a Distribution Admin can reject retailers.'))
        self.ensure_one()
        if self.approval_state != 'to_approve':
            raise UserError(_('Only a retailer waiting for approval can be rejected (%(retailer)s is %(state)s).',
                              retailer=self.display_name, state=dist_state_label(self, 'approval_state')))
        return {'type': 'ir.actions.act_window', 'res_model': 'dist.retailer.reject.wizard', 'view_mode': 'form',
                'target': 'new', 'name': _('Reject retailer'), 'context': {'default_retailer_id': self.id}}

    @api.depends('phone')
    def _compute_phone_normalized(self):
        for rec in self:
            rec.phone_normalized = re.sub(r'\D', '', rec.phone or '') or False

    @api.depends('phone_normalized', 'company_id')
    def _compute_duplicate_phone_ids(self):
        """FR-RET-03 / BR-38 (Q-14): other retailers of the same company with the same digits,
        archived ones included, within what the user may read."""
        for rec in self:
            if not rec.phone_normalized:
                rec.duplicate_phone_ids = False
                continue
            others = self.with_context(active_test=False).search([
                ('phone_normalized', '=', rec.phone_normalized), ('company_id', '=', rec.company_id.id),
                ('id', '!=', rec._origin.id or 0)])
            rec.duplicate_phone_ids = others

    @api.depends('ref', 'shop_name', 'name')
    def _compute_display_name(self):
        for rec in self:
            ref = rec.ref if rec.ref and rec.ref != '/' else _('New')
            rec.display_name = '[%s] %s – %s' % (ref, rec.shop_name or '', rec.name or '')

    @api.model_create_multi
    def create(self, vals_list):
        """SM-07-T01 / FR-RET-01/02: office creation by ADM/SUP (ACL), state approved, code from the
        sequence, currency = distribution pricelist currency (Q-05: SET-G-01 required)."""
        # DEC-113 P-12: a distributor proposes retailers only through the validated sync service (INT-API-15)
        if self.env.user.has_group(DST) and not (self._dist_is_system() and self.env.context.get('dist_api_proposal')):
            raise UserError(_('Retailers are proposed only through the app synchronisation.'))
        self._dist_check_protected_create(vals_list)
        for vals in vals_list:
            company = self.env['res.company'].browse(vals.get('company_id') or self.env.company.id)
            company._dist_check_settings(['dist_pricelist_id'])
            if not self._dist_is_system():
                vals['ref'] = self.env['ir.sequence'].with_company(company).next_by_code('dist.retailer')
                vals['currency_id'] = company.dist_pricelist_id.currency_id.id
            if not vals.get('ref') or vals.get('ref') == '/':
                vals['ref'] = self.env['ir.sequence'].with_company(company).next_by_code('dist.retailer')
            if not vals.get('currency_id'):
                vals['currency_id'] = company.dist_pricelist_id.currency_id.id
        return super().create(vals_list)

    def write(self, vals):
        """FLD-02: server-owned fields only through actions. FR-RET-10: ADM/SUP may change the region."""
        self._dist_check_protected_write(vals)
        if 'company_id' in vals and not self._dist_is_system() and any(r.company_id.id != vals['company_id'] for r in self):
            raise UserError(_('The company of a retailer cannot be changed.'))
        return super().write(vals)

    def unlink(self):
        raise UserError(_('Retailers cannot be deleted; archive them instead.'))

    def action_approve(self):
        """SM-07-T03 / FR-RET-05: SUP and ADM approve a retailer that is to be approved."""
        self._dist_check_groups(SUP, ADM, message=_('Only a Supervisor or a Distribution Admin can approve retailers.'))
        for rec in self:
            if rec.approval_state != 'to_approve':
                raise UserError(_('Only a retailer waiting for approval can be approved (%(retailer)s is %(state)s).',
                                  retailer=rec.display_name, state=dist_state_label(rec, 'approval_state')))
        self._dist_system().write({'approval_state': 'approved', 'approved_by_id': self.env.uid,
                                   'approved_on': fields.Datetime.now()})
        return True
