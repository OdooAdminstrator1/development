from odoo import _, api, fields, models
from odoo.exceptions import AccessError

G_ADMIN = 'dist_van_sales.group_dist_admin'
G_ACCOUNTANT = 'dist_van_sales.group_dist_accountant'
G_AUDITOR = 'dist_van_sales.group_dist_auditor'
G_SCOPED = ('dist_van_sales.group_dist_keeper', 'dist_van_sales.group_dist_cashier',
            'dist_van_sales.group_dist_supervisor')


class ResUsers(models.Model):
    _inherit = 'res.users'

    # X-02, FR-USR-01 (DEC-091). No field-level ``groups``: record rules read it for every user.
    dist_allowed_warehouse_ids = fields.Many2many(
        'stock.warehouse', 'dist_user_warehouse_rel', 'user_id', 'warehouse_id',
        string='Allowed distribution warehouses',
        help='Warehouse Keepers, Cashiers and Supervisors see and change distribution records '
             'of these warehouses only.')
    # X-03 (DEC-090): used by the distributor record rules RR-02*/RR-03
    dist_distributor_ids = fields.One2many('dist.distributor', 'user_id', string='Distributor records')
    # X-02a / X-02b (DEC-101, D4): used by the global read/write rules RR-04e/f (Steps 5-6).
    dist_scoped_read = fields.Boolean(
        string='Distribution read scope restricted', compute='_compute_dist_scope', compute_sudo=True)
    dist_scoped_write = fields.Boolean(
        string='Distribution write scope restricted', compute='_compute_dist_scope', compute_sudo=True)

    # FR-USR-02: WHK, CSH and SUP see and change only records of their allowed warehouses (RR-04).
    @api.depends('groups_id')
    def _compute_dist_scope(self):
        """X-02a: WHK/CSH/SUP and none of ADM, ACC, AUD. X-02b: WHK/CSH/SUP and none of ADM, ACC."""
        ref = self.env.ref
        scoped = self.env['res.groups'].browse([ref(x).id for x in G_SCOPED])
        admin, acc, aud = ref(G_ADMIN), ref(G_ACCOUNTANT), ref(G_AUDITOR)
        for user in self:
            groups = user.groups_id  # contains implied groups
            is_scoped = bool(groups & scoped)
            unscoped_write = admin in groups or acc in groups
            user.dist_scoped_write = is_scoped and not unscoped_write
            user.dist_scoped_read = is_scoped and not (unscoped_write or aud in groups)

    def _dist_check_warehouse_scope_writer(self):
        """FR-USR-01: only ADM (or a Settings administrator) may set allowed warehouses."""
        if self.env.su:
            return
        user = self.env.user
        if not (user.has_group(G_ADMIN) or user.has_group('base.group_system')):
            raise AccessError(_('Only a Distribution Admin can change the allowed distribution warehouses.'))

    @api.model_create_multi
    def create(self, vals_list):
        if any(vals.get('dist_allowed_warehouse_ids') for vals in vals_list):
            self._dist_check_warehouse_scope_writer()
        return super().create(vals_list)

    def write(self, vals):
        if 'dist_allowed_warehouse_ids' in vals:
            self._dist_check_warehouse_scope_writer()
        res = super().write(vals)
        if 'dist_allowed_warehouse_ids' in vals:
            # ISSUE-34: record-rule domains are cached per user; make the new scope effective now.
            self.env.registry.clear_cache()
        return res
