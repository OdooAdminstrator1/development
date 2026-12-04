from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

G_ADMIN = 'dist_van_sales.group_dist_admin'


def _is_inside(location, parent, strict=True):
    """True if ``location`` lies in the subtree of ``parent`` (parent_path based)."""
    if not location or not parent:
        return False
    if strict and location == parent:
        return False
    return (location.parent_path or '').startswith(parent.parent_path or '-')


class DistWarehouseConfig(models.Model):
    """M-11 — per-warehouse distribution configuration (Part 07 §7.2, FR-SET-02/03)."""
    _name = 'dist.warehouse.config'
    _description = 'Distribution Warehouse Configuration'
    _rec_name = 'warehouse_id'
    _order = 'company_id, warehouse_id'

    # SET-W-00 (DEC-038)
    warehouse_id = fields.Many2one('stock.warehouse', string='Warehouse', required=True, ondelete='restrict')
    # SET-W-01 … SET-W-04: filled by Initialize (FR-SET-03) when empty. Part 03 marks them
    # required; they are required for operation (checked by the Step-2/3 consumers through
    # ``_dist_check_initialized``), not at database level, because a new configuration is
    # created empty and then initialized.
    vehicles_view_location_id = fields.Many2one('stock.location', string='Vehicles parent location', ondelete='restrict')
    delivery_location_id = fields.Many2one('stock.location', string='Delivery location', ondelete='restrict')
    delivery_picking_type_id = fields.Many2one(
        'stock.picking.type', string='Distribution Delivery operation type', ondelete='restrict')
    delivery_route_id = fields.Many2one(
        'stock.route', string='Distribution Delivery route', readonly=True, ondelete='restrict')
    # SET-W-05
    active = fields.Boolean(default=True)
    company_id = fields.Many2one(related='warehouse_id.company_id', store=True, string='Company')
    # Operational readiness: all four SET-W-01 … SET-W-04 set AND coherent (RV-S1-02).
    is_initialized = fields.Boolean(string='Initialized', compute='_compute_is_initialized', compute_sudo=True)
    coherence_issues = fields.Text(string='Configuration problems', compute='_compute_is_initialized', compute_sudo=True)

    _sql_constraints = [
        ('warehouse_uniq', 'unique(warehouse_id)',
         'A distribution configuration already exists for this warehouse.'),  # FR-SET-02
    ]

    @api.depends(
        'warehouse_id', 'warehouse_id.view_location_id', 'warehouse_id.view_location_id.parent_path',
        'warehouse_id.out_type_id', 'company_id',
        'vehicles_view_location_id', 'vehicles_view_location_id.usage', 'vehicles_view_location_id.parent_path',
        'vehicles_view_location_id.active', 'vehicles_view_location_id.company_id',
        'delivery_location_id', 'delivery_location_id.usage', 'delivery_location_id.parent_path',
        'delivery_location_id.active', 'delivery_location_id.company_id', 'delivery_location_id.dist_vehicle_id',
        'delivery_picking_type_id', 'delivery_picking_type_id.code', 'delivery_picking_type_id.warehouse_id',
        'delivery_picking_type_id.active', 'delivery_picking_type_id.company_id',
        'delivery_picking_type_id.default_location_src_id', 'delivery_picking_type_id.default_location_dest_id',
        'delivery_route_id', 'delivery_route_id.active', 'delivery_route_id.company_id',
        'delivery_route_id.rule_ids', 'delivery_route_id.rule_ids.active', 'delivery_route_id.rule_ids.location_src_id',
        'delivery_route_id.rule_ids.location_dest_id', 'delivery_route_id.rule_ids.picking_type_id',
        'delivery_route_id.rule_ids.action', 'delivery_route_id.rule_ids.procure_method')
    def _compute_is_initialized(self):
        """DEC-102: operational readiness = all four references set AND every SET-W-01 … SET-W-04
        rule satisfied by the referenced records as they are now."""
        for cfg in self:
            issues = cfg._dist_setup_issues()
            complete = bool(cfg.vehicles_view_location_id and cfg.delivery_location_id
                            and cfg.delivery_picking_type_id and cfg.delivery_route_id)
            cfg.is_initialized = complete and not issues
            cfg.coherence_issues = '\n'.join(issues) or False

    def _dist_setup_issues(self):
        """Single validation of SET-W-01 … SET-W-04 shared by saving (constraint), Initialize and
        operational readiness (review 11). It reads the referenced stock records as they are now,
        so standard stock administration edits (usage, hierarchy, code, warehouse, archiving,
        company) are reflected. Returns readable problems; empty list = valid."""
        self.ensure_one()
        cfg = self  # caller's rights; the readiness compute runs with compute_sudo
        wh, company = cfg.warehouse_id, cfg.company_id
        wh_name = wh.display_name
        view = wh.view_location_id
        customers = self.env.ref('stock.stock_location_customers')
        veh, loc, pt, route = (cfg.vehicles_view_location_id, cfg.delivery_location_id,
                               cfg.delivery_picking_type_id, cfg.delivery_route_id)
        issues = []

        def company_ok(rec):
            return not rec.company_id or rec.company_id == company

        # SET-W-01
        if veh:
            if veh.usage != 'view':
                issues.append(_('The vehicles parent location must be a view location.'))
            if not _is_inside(veh, view):
                issues.append(_('The vehicles parent location must be inside the warehouse %s.', wh_name))
            if not veh.active:
                issues.append(_('The vehicles parent location %s is archived.', veh.display_name))
            if not company_ok(veh):
                issues.append(_('The vehicles parent location %s belongs to another company.', veh.display_name))
        # SET-W-02
        if loc:
            if loc.usage != 'internal':
                issues.append(_('The delivery location must be an internal location.'))
            if not _is_inside(loc, view):
                issues.append(_('The delivery location must be inside the warehouse %s.', wh_name))
            if veh and _is_inside(loc, veh, strict=False):
                issues.append(_('The delivery location must not be a vehicle location.'))
            elif self.env['stock.location'].with_context(active_test=False).search_count(
                    [('id', 'parent_of', loc.id), ('dist_vehicle_id', '!=', False)]):
                # X-05 (Step 2): an actual vehicle location (or a location inside one) is never Delivery
                issues.append(_('The delivery location must not be a vehicle location.'))
            if not loc.active:
                issues.append(_('The delivery location %s is archived.', loc.display_name))
            if not company_ok(loc):
                issues.append(_('The delivery location %s belongs to another company.', loc.display_name))
        # SET-W-03
        if pt:
            if pt.code != 'outgoing':
                issues.append(_('The Distribution Delivery operation type must be an outgoing (delivery) type.'))
            if pt.warehouse_id != wh:
                issues.append(_('The Distribution Delivery operation type must belong to the warehouse %s.', wh_name))
            if pt == wh.out_type_id:
                issues.append(_("The Distribution Delivery operation type must not be the warehouse's standard Delivery Orders type."))
            if not pt.active:
                issues.append(_('The operation type %s is archived.', pt.display_name))
            if not company_ok(pt):
                issues.append(_('The operation type %s belongs to another company.', pt.display_name))
            if not loc:
                issues.append(_('An operation type is set but no Delivery location.'))
            elif pt.default_location_src_id != loc:
                issues.append(_('The default source location of the operation type %(type)s is not the Delivery location %(loc)s.',
                                type=pt.display_name, loc=loc.display_name))
            if pt.default_location_dest_id != customers:
                issues.append(_('The default destination of the operation type %s is not Partners/Customers.', pt.display_name))
        # SET-W-04 / SDD-07
        if route:
            if not (loc and pt):
                issues.append(_('A route is set but the Delivery location or the operation type is missing.'))
            if not route.active:
                issues.append(_('The route %s is archived.', route.display_name))
            if not company_ok(route):
                issues.append(_('The route %s belongs to another company.', route.display_name))
            rules = route.rule_ids  # active rules only
            if len(rules) != 1:
                issues.append(_('The route %(route)s must have exactly one rule (it has %(count)s).',
                                route=route.display_name, count=len(rules)))
            for rule in rules:
                if (rule.action, rule.procure_method) != ('pull', 'make_to_stock'):
                    issues.append(_('The rule %s must be a "pull from stock" (make to stock) rule.', rule.display_name))
                if loc and rule.location_src_id != loc:
                    issues.append(_('The rule %(rule)s does not take from the Delivery location %(loc)s.',
                                    rule=rule.display_name, loc=loc.display_name))
                if rule.location_dest_id != customers:
                    issues.append(_('The rule %s does not deliver to Partners/Customers.', rule.display_name))
                if pt and rule.picking_type_id != pt:
                    issues.append(_('The rule %(rule)s does not use the operation type %(type)s.',
                                    rule=rule.display_name, type=pt.display_name))
        return issues

    @api.constrains('warehouse_id', 'vehicles_view_location_id', 'delivery_location_id',
                    'delivery_picking_type_id', 'delivery_route_id')
    def _check_setup(self):
        """SET-W-01 … SET-W-04 on save: the same validation as readiness; a change that leaves the
        configuration invalid is rejected as a whole."""
        for cfg in self:
            issues = cfg._dist_setup_issues()
            if issues:
                raise ValidationError(_('Inconsistent distribution configuration for %(wh)s:\n%(issues)s\n'
                                        'Change the operation type and the route rule first (Inventory Administrator), '
                                        'then the configuration.', wh=cfg.warehouse_id.display_name,
                                        issues='\n'.join(issues)))

    @api.model_create_multi
    def create(self, vals_list):
        """SET-W-04: the route is set by Initialize only — also when it would arrive through a
        context default (default_get), not just through vals (review 11)."""
        if not self.env.su:
            for vals in vals_list:
                route = vals.get('delivery_route_id')
                if 'delivery_route_id' not in vals:
                    route = self.default_get(['delivery_route_id']).get('delivery_route_id')
                if route:
                    raise UserError(_('The Distribution Delivery route is created by "Initialize" only.'))
        return super().create(vals_list)

    def write(self, vals):
        # SET-W-04: the route is read-only; only Initialize (system effect SE-02, superuser
        # environment) writes it. A context flag would be forgeable over RPC, so the check
        # relies on the environment's superuser mode, which a caller cannot set.
        if 'delivery_route_id' in vals and not self.env.su:
            raise UserError(_('The Distribution Delivery route is created by "Initialize" only.'))
        if not self.env.su:
            # RV-S1-02: a set SET-W-01 … SET-W-03 value cannot be cleared (it would leave a partial,
            # non-operational configuration behind; FR-SET-08 governs later changes).
            for name in ('vehicles_view_location_id', 'delivery_location_id', 'delivery_picking_type_id'):
                if name in vals and not vals[name] and any(cfg[name] for cfg in self):
                    raise ValidationError(_('"%s" cannot be cleared once set.', self._fields[name].get_description(self.env)['string']))
        if 'vehicles_view_location_id' in vals and not self.env.su:
            # Q-07: the Vehicles parent cannot be changed or removed while vehicles (archived
            # included) of the warehouse have their locations under it.
            for cfg in self:
                if cfg.vehicles_view_location_id.id != vals['vehicles_view_location_id'] and cfg._dist_vehicles():
                    raise UserError(_('The vehicles parent location of %(wh)s cannot be changed: vehicles %(names)s '
                                      'use it.', wh=cfg.warehouse_id.display_name,
                                      names=', '.join(cfg._dist_vehicles().mapped('display_name'))))
        changing = [n for n in ('vehicles_view_location_id', 'delivery_location_id', 'delivery_picking_type_id') if n in vals]
        if changing and not self.env.su:
            # FR-SET-08 (DEC-038): SET-W-01 … SET-W-03 are fixed while the warehouse has vehicles with stock or
            # distributor-days that are not Posted (the caller's rights: ADM reads days and van stock).
            for cfg in self:
                if not any(cfg[n].id and cfg[n].id != vals[n] for n in changing):
                    continue
                blockers = cfg._dist_config_change_blockers()
                if blockers:
                    raise UserError(_('The distribution configuration of %(wh)s cannot be changed: %(why)s',
                                      wh=cfg.warehouse_id.display_name, why='; '.join(blockers)))
        if 'warehouse_id' in vals and not self.env.su:
            for cfg in self:
                if cfg.warehouse_id.id != vals['warehouse_id'] and (
                        cfg.vehicles_view_location_id or cfg.delivery_location_id
                        or cfg.delivery_picking_type_id or cfg.delivery_route_id):
                    raise UserError(_('The warehouse of the initialized distribution configuration of %s cannot be '
                                      'changed.', cfg.warehouse_id.display_name))
        return super().write(vals)

    def _dist_config_change_blockers(self):
        self.ensure_one()
        blockers = []
        days = self.env['dist.distributor.day'].search([('warehouse_id', '=', self.warehouse_id.id), ('state', '!=', 'posted')])
        if days:
            blockers.append(_('distributor-days not posted: %s', ', '.join(days[:5].mapped('name'))))
        loaded = self._dist_vehicles().filtered(lambda v: v._dist_van_quantities())
        if loaded:
            blockers.append(_('vehicles with stock: %s', ', '.join(loaded.mapped('display_name'))))
        return blockers

    def _dist_vehicles(self):
        self.ensure_one()
        return self.env['dist.vehicle'].with_context(active_test=False).search(
            [('home_warehouse_id', '=', self.warehouse_id.id)])

    def unlink(self):
        """Q-07: a configuration whose warehouse has vehicles (archived included) cannot be deleted;
        archive it instead (SET-W-05)."""
        for cfg in self:
            if self.env['dist.vehicle'].with_context(active_test=False).search_count(
                    [('home_warehouse_id', '=', cfg.warehouse_id.id)]):
                raise UserError(_('The configuration of %s has vehicles; archive it instead of deleting it.',
                                  cfg.warehouse_id.display_name))
        return super().unlink()

    # ------------------------------------------------------------------ Initialize (FR-SET-03)
    def action_initialize(self):
        """FR-SET-03, SET-W-01 … SET-W-04, SDD-07; system effect SE-02
        ``stock_config.initialize_warehouse`` (Part 08 §8.7, DEC-101 D2).

        Checks as the caller first: ADM group (FR-SEC-02 pattern), write access to the
        configuration (ACL + RR-01/RR-04d/RR-05), active configuration, warehouse company in the
        caller's allowed companies. Then locks the configuration row and creates only the missing
        items with internally built values. Existing values are never replaced; a second press
        creates nothing. No other stock record is created or modified.
        """
        if not self.env.user.has_group(G_ADMIN):
            raise AccessError(_('Only a Distribution Admin can initialize a warehouse configuration.'))
        self.check_access_rights('write')
        self.check_access_rule('write')
        created = {'locations': 0, 'picking_types': 0, 'routes': 0, 'rules': 0}
        for cfg in self:
            if not cfg.active:
                raise UserError(_('The configuration of %s is archived; it cannot be initialized.', cfg.warehouse_id.display_name))
            if cfg.company_id not in self.env.companies:
                raise AccessError(_('The warehouse %s belongs to a company you have not selected.', cfg.warehouse_id.display_name))
            # Row lock serializes concurrent Initialize presses on the same configuration (IG-05:
            # raw SQL only for row locks). Under REPEATABLE READ a second transaction that waited
            # for a committed first press fails with a serialization error and is retried by the
            # Odoo request layer with a fresh snapshot; the retry then finds the fields filled.
            self.env.cr.execute('SELECT id FROM dist_warehouse_config WHERE id = %s FOR UPDATE', [cfg.id])
            cfg.invalidate_recordset()
            issues = cfg._dist_setup_issues()
            if issues:
                # SE-02 creates missing items only; it never edits existing stock records.
                raise UserError(_('Initialize cannot continue for %(wh)s because existing records are inconsistent:\n'
                                  '%(issues)s\nAn Inventory Administrator must correct the operation type or route rule.',
                                  wh=cfg.warehouse_id.display_name, issues='\n'.join(issues)))
            counts = cfg.sudo()._dist_initialize_missing()  # SE-02 stock_config.initialize_warehouse (DEC-101)
            for key, value in counts.items():
                created[key] += value
        total = sum(created.values())
        message = _('Initialization complete: %(loc)s location(s), %(pt)s operation type(s), %(route)s route(s), '
                    '%(rule)s rule(s) created.', loc=created['locations'], pt=created['picking_types'],
                    route=created['routes'], rule=created['rules']) if total else \
            _('Nothing to create: the configuration is already initialized.')
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {'type': 'success', 'message': message, 'sticky': False,
                       'next': {'type': 'ir.actions.act_window_close'}},
        }

    def _dist_initialize_missing(self):
        """Body of SE-02; runs in the superuser environment on one locked, checked config.
        All values are built here from the configuration's own warehouse."""
        self.ensure_one()
        if not self.env.su:
            raise AccessError(_('Only a Distribution Admin can initialize a warehouse configuration.'))
        wh = self.warehouse_id
        if not wh.view_location_id:
            raise UserError(_('The warehouse %s has no view location.', wh.display_name))
        company = wh.company_id
        Location = self.env['stock.location']
        counts = {'locations': 0, 'picking_types': 0, 'routes': 0, 'rules': 0}
        vals = {}
        vehicles = self.vehicles_view_location_id
        if not vehicles:
            vehicles = Location.create({
                'name': 'Vehicles', 'usage': 'view', 'location_id': wh.view_location_id.id, 'company_id': company.id})
            vals['vehicles_view_location_id'] = vehicles.id
            counts['locations'] += 1
        delivery = self.delivery_location_id
        if not delivery:
            delivery = Location.create({
                'name': 'Distribution Delivery', 'usage': 'internal', 'location_id': wh.view_location_id.id,
                'company_id': company.id})
            vals['delivery_location_id'] = delivery.id
            counts['locations'] += 1
        customers = self.env.ref('stock.stock_location_customers')
        picking_type = self.delivery_picking_type_id
        if not picking_type:
            picking_type = self.env['stock.picking.type'].create({
                'name': 'Distribution Delivery', 'code': 'outgoing', 'sequence_code': 'DD',
                'warehouse_id': wh.id, 'company_id': company.id,
                'default_location_src_id': delivery.id, 'default_location_dest_id': customers.id,
            })
            vals['delivery_picking_type_id'] = picking_type.id
            counts['picking_types'] += 1
        if not self.delivery_route_id:
            route = self.env['stock.route'].create({
                'name': 'Distribution Delivery: %s' % wh.code,
                'sale_selectable': True, 'warehouse_selectable': False, 'product_selectable': False,
                'company_id': company.id,
                'rule_ids': [(0, 0, {
                    'name': '%s: Distribution Delivery → Customers' % wh.code,
                    'action': 'pull', 'location_src_id': delivery.id, 'location_dest_id': customers.id,
                    'picking_type_id': picking_type.id, 'procure_method': 'make_to_stock',
                    'company_id': company.id,
                })],
            })
            vals['delivery_route_id'] = route.id
            counts['routes'] += 1
            counts['rules'] += len(route.rule_ids)
        if vals:
            self.write(vals)
        return counts

    def _dist_check_initialized(self):
        """Operational guard for later steps (vehicles, top-ups, Day SO): SET-W-01 … SET-W-04 must
        be set and coherent (F-S1-03 / RV-S1-02)."""
        for cfg in self:
            issues = cfg._dist_setup_issues()
            if issues:
                raise UserError(_('The distribution configuration of %(wh)s is not usable:\n%(issues)s',
                                  wh=cfg.warehouse_id.display_name, issues='\n'.join(issues)))
            if not cfg.is_initialized:
                raise UserError(_('The distribution configuration of %s is not initialized. Press "Initialize" first.',
                                  cfg.warehouse_id.display_name))
        return True
