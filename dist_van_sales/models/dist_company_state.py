from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .dist_common import dist_lock_wait


class DistCompanyState(models.Model):
    """Company coordination row (FR-SET-05 race fix, assignment 15; proposed with A-16).

    One row per company, created deterministically: for every existing company when the module is
    installed or upgraded (post-init hook / migration) and together with each new company
    (res.company.create). Never created lazily. ``_dist_lock`` locks the rows in company-id order
    and bumps their revision through the ORM, so any transaction whose snapshot predates a
    committed BD opening, BD close or SET-G-01/02 save fails with 40001 and is retried on fresh data.
    """
    _name = 'dist.company.state'
    _inherit = ['dist.protected.mixin']
    _description = 'Distribution company coordination'
    _rec_name = 'company_id'
    _dist_protected_fields = ('company_id', 'lock_seq')

    company_id = fields.Many2one('res.company', required=True, readonly=True, ondelete='cascade', index=True)
    lock_seq = fields.Integer(string='Lock revision', readonly=True, required=True, default=0)   # M-19: Req Yes

    _sql_constraints = [('company_uniq', 'unique(company_id)', 'One coordination row per company.')]

    @api.model_create_multi
    def create(self, vals_list):
        if not self._dist_is_system():
            raise UserError(_('Company coordination rows are created by the system only.'))
        return super().create(vals_list)

    def write(self, vals):
        if not self._dist_is_system():
            raise UserError(_('Company coordination rows are written by the system only.'))
        return super().write(vals)

    def unlink(self):
        if not self.env.su:
            raise UserError(_('Company coordination rows cannot be deleted.'))
        return super().unlink()

    @api.model
    def _dist_ensure_all(self):
        """Install/upgrade: one row for every company that has none (runs as superuser in the hook)."""
        companies = self.env['res.company'].with_context(active_test=False).search([])
        missing = companies - self.search([]).company_id
        self._dist_system().create([{'company_id': c.id} for c in missing])

    @api.model
    def _dist_lock(self, companies, bump=True):
        """Lock the coordination rows of ``companies`` (ascending company id) before any read of the
        protected facts (settings SET-G-01/02, open Business Days).

        ``bump`` (Business Day opening/closing; ADM/SUP rights): also increment the revision, so a
        settings save whose snapshot predates it fails with 40001. A settings save locks without
        bumping (its own UPDATE of the company row is what a stale BD opening detects, through the
        company-row lock that opening takes), so Settings administrators need no write right here."""
        if not companies:
            return self.browse()
        ids = tuple(sorted(companies.ids))
        dist_lock_wait(self.env.cr)
        self.env.cr.execute('SELECT id FROM dist_company_state WHERE company_id IN %s ORDER BY company_id FOR UPDATE', [ids])
        rows = self.browse([r[0] for r in self.env.cr.fetchall()])
        if len(rows) != len(ids):
            raise UserError(_('The distribution coordination record of a company is missing; upgrade the '
                              'Distribution module.'))
        if not bump:
            return rows
        rows.invalidate_recordset(['lock_seq'])
        for row in rows:
            row._dist_system().write({'lock_seq': row.lock_seq + 1})
        rows.flush_recordset(['lock_seq'])
        return rows
