"""Corrections after Business Day close (W-06, FR-COR-01 … 05, DEC-115 / D-16).

Links on the standard documents (Part 03): X-09 ``stock.picking``, X-10 ``stock.scrap``, X-15 ``sale.order``
(in ``sale_order.py``), X-23 ``account.move`` and X-24 ``stock.move`` ``dist_correction_of_day_id``; X-07, X-10,
X-11 and X-23 ``dist_business_day_id`` hold the hosting open BD. They are written only by W-06 under the module
sentinel (never ``sudo``): the documents themselves are created with the caller's standard rights. Nothing is
written on the closed BD; its correction lists are computed (FR-COR-05, M-12 ``correction_move_ids``).
"""
from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .dist_common import _SYSTEM_TOKEN

CORRECTION_LINK = ('dist_correction_of_day_id',)


def _dist_correction_env(env):
    return env.context.get('dist_system_write') is _SYSTEM_TOKEN or env.su


class StockMoveCorrection(models.Model):
    _inherit = 'stock.move'

    # X-24 (DEC-115, D-16 d = B): marker on the inventory moves of a count correction
    dist_correction_of_day_id = fields.Many2one('dist.business.day', string='Correction of', readonly=True, copy=False,
                                                index=True)

    @api.model_create_multi
    def create(self, vals_list):
        if not _dist_correction_env(self.env) and any(v.get('dist_correction_of_day_id') for v in vals_list):
            raise UserError(_('Correction links are set by "Record correction" only.'))
        moves = super().create(vals_list)
        capture = self.env.context.get('dist_count_correction')
        if isinstance(capture, _CountCapture) and capture.live:
            capture.move_ids.extend(moves.ids)
        return moves

    def write(self, vals):
        if 'dist_correction_of_day_id' in vals and not _dist_correction_env(self.env):
            raise UserError(_('Correction links are set by "Record correction" only.'))
        return super().write(vals)


class _CountCapture:
    """Python object (not JSON-transportable) that collects the moves created by one standard count apply."""
    __slots__ = ('live', 'move_ids')

    def __init__(self):
        self.live = False
        self.move_ids = []


class StockPickingCorrection(models.Model):
    _inherit = 'stock.picking'

    dist_correction_of_day_id = fields.Many2one('dist.business.day', string='Correction of', readonly=True, copy=False,
                                                index=True)                                                   # X-09
    _DIST_FIELDS = ('dist_transfer_kind', 'dist_distributor_day_id', 'dist_business_day_id', 'dist_correction_of_day_id')


class StockScrapCorrection(models.Model):
    _inherit = 'stock.scrap'

    dist_correction_of_day_id = fields.Many2one('dist.business.day', string='Correction of', readonly=True, copy=False,
                                                index=True)                                                   # X-10

    @api.model_create_multi
    def create(self, vals_list):
        if not _dist_correction_env(self.env) and any(v.get('dist_correction_of_day_id') for v in vals_list):
            raise UserError(_('Correction links are set by "Record correction" only.'))
        return super().create(vals_list)

    def write(self, vals):
        if 'dist_correction_of_day_id' in vals and not _dist_correction_env(self.env):
            raise UserError(_('Correction links are set by "Record correction" only.'))
        return super().write(vals)


class AccountMoveCorrection(models.Model):
    _inherit = 'account.move'

    # X-23 (DEC-021, DEC-115): credit notes and money-correction entries recorded by W-06 (ACC)
    dist_business_day_id = fields.Many2one('dist.business.day', string='Hosting Business Day', readonly=True, copy=False,
                                           index=True)
    dist_correction_of_day_id = fields.Many2one('dist.business.day', string='Correction of', readonly=True, copy=False,
                                                index=True)

    @api.model_create_multi
    def create(self, vals_list):
        if not _dist_correction_env(self.env) and any(
                v.get('dist_business_day_id') or v.get('dist_correction_of_day_id') for v in vals_list):
            raise UserError(_('Correction links are set by "Record correction" only.'))
        return super().create(vals_list)

    def write(self, vals):
        if {'dist_business_day_id', 'dist_correction_of_day_id'} & set(vals) and not _dist_correction_env(self.env)                 and not self._dist_payment_mirror(vals):
            raise UserError(_('Correction links are set by "Record correction" only.'))
        return super().write(vals)

    def _dist_payment_mirror(self, vals):
        """Standard ``account.payment.create`` copies the payment's stored fields that its journal entry also has onto
        that entry; X-18 ``dist_business_day_id`` of a payment shares the name of X-23. Only that copy is allowed: the
        same value as the entry's own payment, never the correction link."""
        if 'dist_correction_of_day_id' in vals:
            return False
        linked = self.env['account.payment'].browse(vals['payment_id']) if vals.get('payment_id') else None
        return bool(self) and all((linked or m.payment_id) and (linked or m.payment_id).dist_business_day_id.id
                                  == (vals['dist_business_day_id'] or False) for m in self)


class DistBusinessDayCorrections(models.Model):
    _inherit = 'dist.business.day'

    # FR-COR-04 / FR-BD-06 "Corrections": computed as the reader (records the reader can read), never stored on
    # the closed BD (FR-COR-05); M-12 correction_move_ids from the X-24 marker (DEC-115)
    correction_count = fields.Integer(compute='_compute_corrections')
    correction_sale_order_ids = fields.Many2many('sale.order', compute='_compute_corrections', string='Extra sales orders')
    correction_picking_ids = fields.Many2many('stock.picking', compute='_compute_corrections', string='Transfers')
    correction_scrap_ids = fields.Many2many('stock.scrap', compute='_compute_corrections', string='Scraps')
    correction_account_move_ids = fields.Many2many('account.move', compute='_compute_corrections',
                                                   string='Credit notes and entries')
    correction_move_ids = fields.Many2many('stock.move', compute='_compute_corrections', string='Count corrections')

    _DIST_CORRECTION_MODELS = (('correction_sale_order_ids', 'sale.order'), ('correction_picking_ids', 'stock.picking'),
                               ('correction_scrap_ids', 'stock.scrap'), ('correction_account_move_ids', 'account.move'),
                               ('correction_move_ids', 'stock.move'))

    def _compute_corrections(self):
        for bd in self:
            total = 0
            for name, model in self._DIST_CORRECTION_MODELS:
                Model = self.env[model]
                if not bd.id or not Model.check_access_rights('read', raise_exception=False):
                    bd[name] = Model
                    continue
                records = Model.search([('dist_correction_of_day_id', '=', bd.id)])
                bd[name] = records
                total += len(records)
            bd.correction_count = total

    def action_record_correction(self):
        """FR-COR-01 / §8.5: opens W-06 on a closed BD; the wizard offers only the caller's types."""
        self.ensure_one()
        wizard = self.env['dist.correction.wizard'].create({'correction_of_day_id': self.id})
        return {'type': 'ir.actions.act_window', 'res_model': 'dist.correction.wizard', 'res_id': wizard.id,
                'view_mode': 'form', 'target': 'new', 'name': _('Record correction')}

    def action_open_corrections(self):
        """FR-BD-06 "Corrections": the documents recorded for this closed BD that the reader can read."""
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': _('Corrections of %s', self.name), 'res_model': 'dist.business.day',
                'res_id': self.id, 'view_mode': 'form',
                'views': [(self.env.ref('dist_van_sales.view_dist_business_day_corrections').id, 'form')]}
