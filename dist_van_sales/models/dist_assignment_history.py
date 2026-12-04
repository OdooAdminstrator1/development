from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError


class DistAssignmentHistory(models.Model):
    """M-05 Assignment history (DEC-079, DEC-103). Written only through system effect SE-05
    ``history.record_assignment`` (Part 08 §8.7); every role has read access only (ACL R)."""
    _name = 'dist.assignment.history'
    _description = 'Distributor Assignment History'
    _order = 'date_from desc, id desc'

    distributor_id = fields.Many2one('dist.distributor', required=True, readonly=True, index=True, ondelete='restrict')
    assignment_type = fields.Selection([('vehicle', 'Vehicle'), ('region', 'Region')], required=True, readonly=True)
    vehicle_id = fields.Many2one('dist.vehicle', readonly=True, index=True, ondelete='restrict')
    region_id = fields.Many2one('dist.region', readonly=True, index=True, ondelete='restrict')
    date_from = fields.Datetime(required=True, readonly=True)
    date_to = fields.Datetime(readonly=True)
    changed_by_id = fields.Many2one('res.users', required=True, readonly=True)
    handover_mode = fields.Selection([('zero_stock', 'Zero stock'), ('handover_count', 'Handover count')], readonly=True)
    handover_move_ids = fields.Many2many('stock.move', string='Handover moves', readonly=True)
    is_current = fields.Boolean(compute='_compute_is_current', string='Current')
    company_id = fields.Many2one('res.company', required=True, readonly=True, index=True)

    def _compute_is_current(self):
        for rec in self:
            rec.is_current = not rec.date_to

    @api.constrains('assignment_type', 'vehicle_id', 'region_id', 'handover_mode')
    def _check_type_fields(self):
        for rec in self:
            if rec.assignment_type == 'vehicle' and not rec.vehicle_id:
                raise ValidationError(_('A vehicle history entry needs a vehicle.'))
            if rec.assignment_type == 'region' and not rec.region_id:
                raise ValidationError(_('A region history entry needs a region.'))
            if rec.assignment_type != 'vehicle' and rec.handover_mode:
                raise ValidationError(_('A handover mode exists only for vehicle history entries.'))

    def unlink(self):
        """NFR-AUD-02: history is never deleted."""
        raise UserError(_('Assignment history cannot be deleted.'))

    @api.model
    def _dist_record_assignment(self, distributor, assignment_type, region=None, vehicle=None, handover_mode=None):
        """SE-05 ``history.record_assignment`` (DEC-103). The caller (trigger) has already checked
        ADM, target access, company and the action guards and holds the row lock on the
        distributor. Records and actor are derived from that checked operation; times come from
        the server. Closes the open entry of the same type and opens the new one, in the
        caller's transaction."""
        distributor.ensure_one()
        if not self.env.user.has_group('dist_van_sales.group_dist_admin'):
            raise AccessError(_('Only a Distribution Admin can change distributor assignments.'))
        now = fields.Datetime.now()
        history = self.sudo()  # SE-05 history.record_assignment (DEC-103, FR-DST-01/02)
        open_rows = history.search([('distributor_id', '=', distributor.id),
                                    ('assignment_type', '=', assignment_type), ('date_to', '=', False)])
        open_rows.write({'date_to': now})
        vals = {'distributor_id': distributor.id, 'assignment_type': assignment_type, 'date_from': now,
                'changed_by_id': self.env.uid, 'company_id': distributor.company_id.id}
        if assignment_type == 'region':
            vals['region_id'] = region.id
        else:
            vals.update({'vehicle_id': vehicle.id, 'handover_mode': handover_mode})
        return history.create(vals)

    @api.model
    def _dist_record_vehicle_reassignment(self, vehicle, old, new, mode, now, moves=None):
        """SE-05 ``history.record_assignment`` for W-02 (DEC-103, FR-VEH-09 as amended by DEC-104/A-13).
        The caller (W-02 confirm) has checked ADM, vehicle and target access, company, the van lock
        and every W-02 guard. Keyed on the vehicle:
        1. closes the open vehicle row of ``old`` (only ``date_to``; actor and handover data kept);
        2. opens a row only for a new assignee (``new``), with the same server time ``now``.
        Inconsistent history is reported, never repaired silently. ``moves`` are the exact inventory
        moves of a completed SE-06 handover count in this transaction; they are linked to the new
        row only (the closed row keeps its own handover data)."""
        vehicle.ensure_one()
        if not self.env.user.has_group('dist_van_sales.group_dist_admin'):
            raise AccessError(_('Only a Distribution Admin can change distributor assignments.'))
        history = self.sudo()  # SE-05 history.record_assignment (DEC-103, FR-VEH-09)
        open_rows = history.search([('assignment_type', '=', 'vehicle'), ('vehicle_id', '=', vehicle.id),
                                    ('date_to', '=', False)])
        if len(open_rows) > 1 or (open_rows and open_rows.distributor_id != old) or (old and not open_rows):
            raise UserError(_('The assignment history of vehicle %s is inconsistent; nothing was changed.',
                              vehicle.display_name))
        open_rows.write({'date_to': now})
        if not new:
            return history.browse()
        if history.search_count([('assignment_type', '=', 'vehicle'), ('distributor_id', '=', new.id),
                                 ('date_to', '=', False)]):
            raise UserError(_('The distributor %s already has an open vehicle assignment; nothing was changed.',
                              new.display_name))
        return history.create({'distributor_id': new.id, 'assignment_type': 'vehicle', 'vehicle_id': vehicle.id,
                               'date_from': now, 'changed_by_id': self.env.uid, 'handover_mode': mode,
                               'handover_move_ids': [(6, 0, moves.ids if moves else [])],
                               'company_id': vehicle.company_id.id})
