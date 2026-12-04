from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from ..models import van_count as se06

# Server-only marker (assignment 17): snapshot fields and line identities are written only here.
_SNAPSHOT_TOKEN = object()
_SNAPSHOT_FIELDS = {'vehicle_id', 'current_distributor_id', 'lock_seq_at_open', 'state'}


def _changes_identity(lines, vals):
    """True when ``vals`` changes anything but ``counted_qty`` on ``lines`` (the web client resends
    unchanged force-saved values, which are accepted)."""
    for line in lines:
        for name, value in vals.items():
            if name == 'counted_qty':
                continue
            current = line[name]
            current = current.id if hasattr(current, '_name') else current
            if (current or False) != (value or False):
                return True
    return False

ADM = 'dist_van_sales.group_dist_admin'


class DistVehicleReassignWizard(models.TransientModel):
    """W-02 (FR-VEH-05…09, BR-17, SDD-17, L-ACT-17). Zero stock: enabled. Handover count (FR-VEH-08):
    wired to SE-06 and GATED (van_count.VAN_COUNT_APPLY_ENABLED) until the supervisor review."""
    _name = 'dist.vehicle.reassign.wizard'
    _description = 'Reassign vehicle'

    vehicle_id = fields.Many2one('dist.vehicle', required=True, readonly=True)
    company_id = fields.Many2one(related='vehicle_id.company_id')
    current_distributor_id = fields.Many2one('dist.distributor', readonly=True,
                                             help='Distributor of the vehicle when the wizard was opened.')
    new_distributor_id = fields.Many2one(
        'dist.distributor', string='New distributor',
        domain="[('company_id', '=', company_id), ('vehicle_id', '=', False), ('account_state', '!=', 'deactivated'), "
               "('id', '!=', current_distributor_id)]",
        help='Leave empty to unassign the vehicle.')
    mode = fields.Selection([('zero_stock', 'Zero stock'), ('handover_count', 'Handover count')],
                            required=True, default='zero_stock')
    state = fields.Selection([('draft', 'Draft'), ('done', 'Done')], default='draft', readonly=True)
    lock_seq_at_open = fields.Integer(readonly=True)
    line_ids = fields.One2many('dist.vehicle.reassign.wizard.line', 'wizard_id', string='Handover count')

    @api.model
    def _dist_check_caller(self, vehicle):
        """§2.1 steps 1–2, as the caller."""
        if not self.env.user.has_group(ADM):
            raise AccessError(_('Only a Distribution Admin can reassign a vehicle.'))
        vehicle.ensure_one()
        vehicle.check_access_rights('write')
        vehicle.check_access_rule('write')
        if vehicle.company_id not in self.env.companies:
            raise AccessError(_('The company %s is not selected.', vehicle.company_id.name))
        if not vehicle.active:
            raise UserError(_('Vehicle %s is archived.', vehicle.display_name))

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        vehicle = self.env['dist.vehicle'].browse(res.get('vehicle_id') or self.env.context.get('default_vehicle_id'))
        if vehicle:
            self._dist_check_caller(vehicle)
            res['current_distributor_id'] = vehicle.distributor_id.id
            res['lock_seq_at_open'] = vehicle.dist_lock_seq
            res['line_ids'] = [(0, 0, vals) for vals in self._dist_line_values(vehicle)]
        return res

    @api.model
    def _dist_line_values(self, vehicle, counted=None):
        """FR-VEH-08 / Q-VF-05: one line per non-zero quant of the van (server-derived identity)."""
        counted = counted or {}
        return [{'quant_id': q.id, 'product_id': q.product_id.id, 'location_id': q.location_id.id, 'lot_id': q.lot_id.id,
                 'package_id': q.package_id.id, 'owner_id': q.owner_id.id, 'quantity': q.quantity,
                 'counted_qty': counted.get(q.id, q.quantity)} for q in vehicle._dist_nonzero_quants()]

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:  # the opening snapshot is derived on the server, never supplied
            vehicle = self.env['dist.vehicle'].browse(vals.get('vehicle_id') or self.env.context.get('default_vehicle_id'))
            self._dist_check_caller(vehicle)
            vals['vehicle_id'] = vehicle.id
            vals['current_distributor_id'] = vehicle.distributor_id.id
            vals['lock_seq_at_open'] = vehicle.dist_lock_seq
            vals.pop('state', None)
            # only the counted quantity is taken from the client, keyed by a quant of this van
            counted = {}
            for command in vals.pop('line_ids', None) or []:
                if command[0] == 0 and command[2].get('quant_id'):
                    counted[command[2]['quant_id']] = command[2].get('counted_qty', 0.0)
            lines = self._dist_line_values(vehicle, counted)
            if set(counted) - {line['quant_id'] for line in lines}:
                raise UserError(_('A count line does not belong to vehicle %s.', vehicle.display_name))
            vals['line_ids'] = [(0, 0, line) for line in lines]
            vals['state'] = 'draft'
        records = super(DistVehicleReassignWizard, self.with_context(dist_reassign_snapshot=_SNAPSHOT_TOKEN)).create(vals_list)
        return records.with_env(self.env)  # the marker never leaves this method

    def write(self, vals):
        """Only the choices (new distributor, mode) and the counted quantities of existing lines may
        change after opening; the snapshot, the state and the line identities are server-only."""
        internal = self.env.su or self.env.context.get('dist_reassign_snapshot') is _SNAPSHOT_TOKEN
        if not internal:
            if _changes_identity(self, {k: vals[k] for k in _SNAPSHOT_FIELDS & set(vals)}):
                raise UserError(_('The reassignment snapshot cannot be edited; reopen the wizard.'))
            for command in vals.get('line_ids') or []:
                if command[0] == 4 or (command[0] == 1 and not _changes_identity(
                        self.env['dist.vehicle.reassign.wizard.line'].browse(command[1]), command[2])):
                    continue
                raise UserError(_('Only the counted quantity of a handover line can be changed.'))
        return super().write(vals)

    def _dist_check_target(self, vehicle, new):
        if not new:
            return
        new.check_access_rule('read')
        if new.company_id != vehicle.company_id:
            raise UserError(_('The new distributor must belong to the company of the vehicle.'))
        if not new.active or new.account_state == 'deactivated':
            raise UserError(_('The distributor %s is not active.', new.display_name))
        if new == vehicle.distributor_id:
            raise UserError(_('The vehicle is already assigned to %s.', new.display_name))
        if new.vehicle_id:  # FR-VEH-06 (DB unique(distributor_id) as backstop)
            raise UserError(_('The distributor %(dist)s already has vehicle %(veh)s.', dist=new.display_name,
                              veh=new.vehicle_id.display_name))

    def action_confirm(self):
        """§2.1–2.4 in one transaction: caller checks, target, van lock → current distributor's days,
        FR-VEH-06, FR-VEH-07 on fresh data, then SE-05 history, assignment and audit note."""
        self.ensure_one()
        if not self.env.su and self.create_uid != self.env.user:   # Odoo 17 does not restrict transient records
            raise AccessError(_('Only the user who opened this reassignment can confirm it.'))
        if self.state == 'done':
            raise UserError(_('This reassignment was already applied.'))
        vehicle, new, old = self.vehicle_id, self.new_distributor_id, self.current_distributor_id
        self._dist_check_caller(vehicle)
        self._dist_check_target(vehicle, new)
        if self.mode == 'handover_count':
            se06.dist_check_van_count_enabled()
        vehicle._dist_lock_van()                           # DEC-105 order: vehicle → its days
        if vehicle.distributor_id != old:
            raise UserError(_('The vehicle assignment changed; reopen the wizard.'))
        if self.mode == 'handover_count' and vehicle.dist_lock_seq != self.lock_seq_at_open + 1:
            raise UserError(_('The van stock changed since the count was opened; count again.'))
        days = old._dist_active_distributor_days() if old else self.env['dist.distributor.day']
        days._dist_lock_versioned()
        days = old._dist_active_distributor_days() if old else days
        if days:                                           # FR-VEH-06
            raise UserError(_('%(dist)s has an open or closing distributor-day (%(days)s); finish closing it first.',
                              dist=old.display_name, days=', '.join(days.mapped('name'))))
        if new:
            new._dist_lock()
            self._dist_check_target(vehicle, new)          # repeated under the lock
        moves = self.env['stock.move']
        if self.mode == 'zero_stock':
            quants = vehicle._dist_nonzero_quants()        # FR-VEH-07 / BR-17 / Q-VF-02 / Q-VF-06
            if quants:
                raise UserError(_('Vehicle %(vehicle)s still holds stock (%(qty)s); use mode "Handover count".',
                                  vehicle=vehicle.display_name,
                                  qty=', '.join('%s %s' % (q.quantity, q.product_id.display_name) for q in quants)))
        else:                                              # FR-VEH-08 through SE-06 (A-17), same transaction
            current = vehicle._dist_nonzero_quants()
            if set(current.ids) != set(self.line_ids.quant_id.ids):
                raise UserError(_('The van stock changed since the count was opened; count again.'))
            lines = [{'product_id': l.product_id.id, 'location_id': l.location_id.id, 'lot_id': l.lot_id.id,
                      'package_id': l.package_id.id, 'owner_id': l.owner_id.id, 'expected_qty': l.quantity,
                      'counted_qty': l.counted_qty} for l in self.line_ids]
            if lines:
                moves = vehicle._dist_apply_van_count(lines, 'handover', lock=False)
        now = fields.Datetime.now()
        self.env['dist.assignment.history']._dist_record_vehicle_reassignment(vehicle, old, new, self.mode, now, moves)
        vehicle._dist_system().write({'distributor_id': new.id or False})
        mode_label = dict(self._fields['mode']._description_selection(self.env))[self.mode]
        if new:
            body = _('Reassigned from %(old)s to %(new)s by %(user)s at %(time)s, mode %(mode)s.',
                     old=old.display_name or _('nobody'), new=new.display_name, user=self.env.user.name,
                     time=fields.Datetime.to_string(now), mode=mode_label)
        else:
            body = _('Unassigned from %(old)s by %(user)s at %(time)s, mode %(mode)s.', old=old.display_name,
                     user=self.env.user.name, time=fields.Datetime.to_string(now), mode=mode_label)
        if moves:                                          # Q-VF-01: the moves are always in the audit trail
            body += ' ' + _('Handover inventory moves: %s.', ', '.join(moves.mapped('reference')))
        vehicle.message_post(body=body)
        self.with_context(dist_reassign_snapshot=_SNAPSHOT_TOKEN).write({'state': 'done'})
        return {'type': 'ir.actions.act_window_close'}


class DistVehicleReassignWizardLine(models.TransientModel):
    """FR-VEH-08 handover count line: identity derived on the server; only ``counted_qty`` is entered."""
    _name = 'dist.vehicle.reassign.wizard.line'
    _description = 'Reassign vehicle - handover count line'

    wizard_id = fields.Many2one('dist.vehicle.reassign.wizard', required=True, ondelete='cascade')
    quant_id = fields.Many2one('stock.quant', readonly=True)
    product_id = fields.Many2one('product.product', readonly=True)
    location_id = fields.Many2one('stock.location', readonly=True)
    lot_id = fields.Many2one('stock.lot', readonly=True)
    package_id = fields.Many2one('stock.quant.package', readonly=True)
    owner_id = fields.Many2one('res.partner', readonly=True)
    quantity = fields.Float(string='On hand', readonly=True, digits='Product Unit of Measure')
    counted_qty = fields.Float(string='Counted', digits='Product Unit of Measure')

    @api.model_create_multi
    def create(self, vals_list):
        if not (self.env.su or self.env.context.get('dist_reassign_snapshot') is _SNAPSHOT_TOKEN):
            raise UserError(_('Handover lines are created by the system only.'))
        return super().create(vals_list)

    def write(self, vals):
        if not (self.env.su or self.env.context.get('dist_reassign_snapshot') is _SNAPSHOT_TOKEN) \
                and _changes_identity(self, vals):
            raise UserError(_('Only the counted quantity of a handover line can be changed.'))
        return super().write(vals)

    def unlink(self):
        if not (self.env.su or self.env.context.get('dist_reassign_snapshot') is _SNAPSHOT_TOKEN):
            raise UserError(_('Handover lines cannot be deleted.'))
        return super().unlink()
