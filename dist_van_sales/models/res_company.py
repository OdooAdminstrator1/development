from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

# SET-G-01 … SET-G-07 (Part 07 §7.1, X-01). The order is the display order of FR-SET-04 messages.
DIST_SETTING_FIELDS = (
    'dist_pricelist_id',
    'dist_customer_id',
    'dist_retailer_creation_mode',
    'dist_unsynced_warning_hours',
    'dist_max_open_days',
    'dist_sales_tax_id',
    'dist_cash_journal_id',
)
G_ADMIN = 'dist_van_sales.group_dist_admin'
G_SETTINGS_ADMIN = 'base.group_system'


class ResCompany(models.Model):
    _inherit = 'res.company'

    # SET-G-01 (DEC-061, DEC-032, DEC-033)
    dist_pricelist_id = fields.Many2one(          # CON-D-06: one company-wide distribution pricelist (VAT-included prices)
        'product.pricelist', string='Distribution pricelist', ondelete='restrict',
        help='Pricelist of the distribution prices; its currency is the distribution currency.')
    # SET-G-02 (DEC-023, DEC-009)
    dist_customer_id = fields.Many2one(
        'res.partner', string='Distribution Customer', ondelete='restrict',
        help='Generic customer of the Day Sales Orders and distribution payments.')
    # SET-G-03 (DEC-040, DEC-099)
    dist_retailer_creation_mode = fields.Selection(
        [('office_only', 'Office only'), ('office_and_app', 'Office + app proposal')],
        string='Retailer creation mode', default='office_only', required=True)
    # SET-G-04 (DEC-068)
    dist_unsynced_warning_hours = fields.Integer(string='Unsynced warning after (hours)', default=12)
    # SET-G-05 (DEC-020, ISS-01, DEC-099)
    dist_max_open_days = fields.Integer(
        string='Maximum Business Day open duration (calendar days)', default=3)
    # SET-G-06 (DEC-033, SDD-09)
    dist_sales_tax_id = fields.Many2one(
        'account.tax', string='Distribution sales tax (price included)', ondelete='restrict')
    # SET-G-07 (DEC-029, SDD-21)
    dist_cash_journal_id = fields.Many2one(
        'account.journal', string='Default distribution cash journal', ondelete='restrict')

    # ------------------------------------------------------------------ authorization (RV-S1-01)
    def _dist_settings_writer_allowed(self):
        """FR-SET-01 / DEC-101 D1: who may set SET-G-01 … SET-G-07 through any ORM/RPC path.

        Allowed: the superuser environment (SE-01 save of the ADM screen, module data),
        Distribution Admins (who still need the standard company write ACL for direct writes)
        and Settings administrators (standard Settings page). The check reads only the user's
        groups and superuser mode, never the context, so it cannot be unlocked by the client.
        """
        if self.env.su:
            return True
        user = self.env.user
        return user.has_group(G_ADMIN) or user.has_group(G_SETTINGS_ADMIN)

    @staticmethod
    def _dist_norm(value):
        if isinstance(value, models.BaseModel):
            return value.id or False
        return value or False

    def _dist_raise_settings_access(self, names):
        labels = self.fields_get(names, ['string'])
        raise AccessError(_('Only a Distribution Admin or a Settings administrator can change the distribution '
                            'settings (%s).', ', '.join(labels[n]['string'] for n in names)))

    @api.model_create_multi
    def create(self, vals_list):
        """Ordinary company creation keeps the canonical defaults; any other *effective* value of a
        distribution setting needs an authorized caller (review 11). Effective = the value in vals,
        else what Odoo would fill in through default_get (context ``default_*`` keys and user
        defaults from ir.default), compared with the field's canonical default."""
        if not self._dist_settings_writer_allowed():
            for vals in vals_list:
                absent = [n for n in DIST_SETTING_FIELDS if n not in vals]
                filled = self.default_get(absent) if absent else {}
                changed = []
                for name in DIST_SETTING_FIELDS:
                    value = vals[name] if name in vals else filled.get(name, False)
                    field = self._fields[name]
                    canonical = field.default(self.browse()) if field.default else False
                    if self._dist_norm(value) != self._dist_norm(canonical):
                        changed.append(name)
                if changed:
                    self._dist_raise_settings_access(changed)
        companies = super().create(vals_list)
        # FR-SET-05 race fix: the coordination row is created with the company (never lazily)
        self.env['dist.company.state']._dist_system().create([{'company_id': c.id} for c in companies])
        return companies

    def write(self, vals):
        """Unrelated company writes and writes that keep the current values pass; a change of a
        distribution setting needs an authorized caller."""
        names = [n for n in DIST_SETTING_FIELDS if n in vals]
        if names and not self._dist_settings_writer_allowed():
            changed = [n for n in names
                       if any(self._dist_norm(company[n]) != self._dist_norm(vals[n]) for company in self)]
            if changed:
                self._dist_raise_settings_access(changed)
        # pre-filter only (unchanged values pass without locking); the decision is re-made under the lock
        candidates = [n for n in self._DIST_LOCKED_WHILE_OPEN if n in vals
                      and any(self._dist_norm(company[n]) != self._dist_norm(vals[n]) for company in self)]
        if candidates:
            self._dist_check_no_open_business_day(candidates, vals)
        return super().write(vals)

    # FR-SET-05 (SET-G-01/02): frozen while a Business Day of the company is open.
    _DIST_LOCKED_WHILE_OPEN = ('dist_pricelist_id', 'dist_customer_id')

    def _dist_check_no_open_business_day(self, names, vals):
        """FR-SET-05 (DEC-107): the caller already passed the settings authority check
        (``_dist_settings_writer_allowed``). Every written company must be selected; then the
        coordination rows of all written companies are locked (ascending, no revision bump) before
        the settings are re-read, and SE-07 answers per company with a Boolean only — no Business
        Day is named, so callers without distribution roles learn nothing else."""
        labels = self.fields_get(names, ['string'])
        fields_txt = ', '.join(labels[n]['string'] for n in names)
        if not self.env.su and self - self.env.companies:
            raise AccessError(_('Select the company before changing its distribution settings.'))
        self.env['dist.company.state']._dist_lock(self, bump=False)
        self.invalidate_recordset(list(names))
        changed = [c for c in self if any(self._dist_norm(c[n]) != self._dist_norm(vals[n]) for n in names)]
        BD = self.env['dist.business.day']
        for company in changed:
            if BD._dist_company_has_open_bd(company):
                raise UserError(_('%(fields)s cannot change while a Business Day of %(company)s is open.',
                                  fields=fields_txt, company=company.name))

    # ------------------------------------------------------------------ validation (Part 07)
    @api.constrains('dist_pricelist_id')
    def _check_dist_pricelist(self):
        """SET-G-01: same company or shared."""
        for company in self:
            pl = company.dist_pricelist_id
            if pl and pl.company_id and pl.company_id != company:
                raise ValidationError(_('The distribution pricelist must belong to the company "%s" or be shared.', company.name))

    @api.constrains('dist_unsynced_warning_hours')
    def _check_dist_unsynced_warning_hours(self):
        """SET-G-04: 1 … 168."""
        for company in self:
            if not 1 <= company.dist_unsynced_warning_hours <= 168:
                raise ValidationError(_('The unsynced warning must be between 1 and 168 hours.'))

    @api.constrains('dist_max_open_days')
    def _check_dist_max_open_days(self):
        """SET-G-05: 1 … 31."""
        for company in self:
            if not 1 <= company.dist_max_open_days <= 31:
                raise ValidationError(_('The maximum Business Day open duration must be between 1 and 31 days.'))

    @api.constrains('dist_sales_tax_id')
    def _check_dist_sales_tax(self):
        """SET-G-06, FR-SET-06: sale tax, price included, same company."""
        for company in self:
            tax = company.dist_sales_tax_id
            if not tax:
                continue
            if tax.type_tax_use != 'sale':
                raise ValidationError(_('The distribution tax must be a sales tax.'))
            if not tax.price_include:
                raise ValidationError(_('The distribution tax must be price-included'))
            if tax.company_id != company:
                raise ValidationError(_('The distribution tax must belong to the company "%s".', company.name))

    @api.constrains('dist_cash_journal_id', 'dist_pricelist_id')
    def _check_dist_cash_journal(self):            # ASM-03: cash journal currency = pricelist currency
        """SET-G-07, FR-SET-06: cash journal; currency empty or = pricelist currency."""
        for company in self:
            journal = company.dist_cash_journal_id
            if not journal:
                continue
            if journal.type != 'cash':
                raise ValidationError(_('The default distribution cash journal must be a cash journal.'))
            if journal.company_id != company:
                raise ValidationError(_('The default distribution cash journal must belong to the company "%s".', company.name))
            pl_currency = company.dist_pricelist_id.currency_id
            if journal.currency_id and pl_currency and journal.currency_id != pl_currency:
                raise ValidationError(_(
                    'The currency of the default distribution cash journal must be empty or equal to the '
                    'distribution pricelist currency (%s).', pl_currency.name))

    # FR-UI-02: guard errors name what blocks the action and the records to fix, in the user's language.
    def _dist_check_settings(self, keys):
        """FR-SET-04: raise one UserError listing every missing setting among ``keys``.

        ``keys`` are field names of DIST_SETTING_FIELDS. Labels are the translated field labels
        of the user's language. Callers (Steps 3, 6, 7) pass the settings they require.
        """
        self.ensure_one()
        unknown = [k for k in keys if k not in DIST_SETTING_FIELDS]
        if unknown:
            raise ValueError('unknown distribution settings: %s' % ', '.join(unknown))
        missing = [k for k in DIST_SETTING_FIELDS if k in keys and not self[k]]
        if missing:
            labels = self.fields_get(missing, ['string'])
            raise UserError(_('Missing setting: %s', ', '.join(labels[k]['string'] for k in missing)))
        return True
