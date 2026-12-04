"""Effective Part 08 tables (SRS v1.5, DEC-101, DEC-103) with the step that enforces each row.

CURRENT_STEP = rows with an integer step <= CURRENT_STEP are enforced; a string step is a
blocker (decision pending) and is reported, not installed.

FR-SEC-01 (subset for Step 1): rows with ``step == 1`` are compared with the installed
records; every other row is reported as ``deferred(step N)``; none is silently omitted.
Group codes: ADM SUP WHK CSH ACC AUD DST; READ = group_dist_read.
"""

CURRENT_STEP = 3

GROUPS = {
    # xml id: (implied ids — direct, exact)
    'group_dist_read': {'base.group_user'},
    'group_dist_auditor': {'dist_van_sales.group_dist_read', 'account.group_account_readonly'},
    'group_dist_keeper': {'dist_van_sales.group_dist_read', 'stock.group_stock_user'},
    'group_dist_cashier': {'dist_van_sales.group_dist_read', 'account.group_account_invoice'},
    'group_dist_accountant': {'dist_van_sales.group_dist_read', 'account.group_account_user',
                              'sales_team.group_sale_salesman_all_leads'},
    'group_dist_supervisor': {'dist_van_sales.group_dist_read', 'stock.group_stock_user',
                              'sales_team.group_sale_salesman_all_leads'},
    'group_dist_admin': {'dist_van_sales.group_dist_supervisor', 'dist_van_sales.group_dist_keeper'},
    'group_dist_distributor': set(),
}

CODE_GROUP = {
    'ADM': 'group_dist_admin', 'SUP': 'group_dist_supervisor', 'WHK': 'group_dist_keeper',
    'CSH': 'group_dist_cashier', 'ACC': 'group_dist_accountant', 'AUD': 'group_dist_auditor',
    'DST': 'group_dist_distributor', 'READ': 'group_dist_read',
}

# §8.2.1 module models, effective per D3: per-role cells; READ only where all backend roles read.
# model: (step, {code: 'CRUD' subset})
ACL_MODULE = {
    'dist.region': (2, {'ADM': 'CRU', 'READ': 'R', 'DST': 'R'}),
    'dist.retailer': (2, {'ADM': 'CRU', 'SUP': 'CRU', 'READ': 'R', 'DST': 'CR'}),  # DST 'C' through the sync service only (DEC-113 P-12)
    'dist.distributor': (2, {'ADM': 'CRU', 'READ': 'R', 'DST': 'R'}),
    'dist.vehicle': (2, {'ADM': 'CRU', 'WHK': 'RU', 'READ': 'R', 'DST': 'R'}),
    'dist.assignment.history': (2, {'ADM': 'R', 'SUP': 'R', 'WHK': 'R', 'AUD': 'R'}),
    'dist.load.template': (2, {'ADM': 'CRUD', 'SUP': 'R', 'WHK': 'CRUD', 'AUD': 'R'}),
    'dist.load.template.line': (2, {'ADM': 'CRUD', 'SUP': 'R', 'WHK': 'CRUD', 'AUD': 'R'}),
    'dist.device': (2, {'ADM': 'RU', 'SUP': 'R', 'AUD': 'R', 'DST': 'R'}),
    'dist.cash.reason': (2, {'ADM': 'CRUD', 'READ': 'R'}),
    'dist.cancel.reason': (2, {'ADM': 'CRUD', 'READ': 'R', 'DST': 'R'}),
    'dist.warehouse.config': (1, {'ADM': 'CRUD', 'SUP': 'R', 'WHK': 'R', 'ACC': 'R', 'AUD': 'R'}),
    'dist.business.day': (3, {'ADM': 'CRU', 'SUP': 'CRU', 'READ': 'R', 'DST': 'R'}),
    # company coordination row (FR-SET-05 race fix, assignment 15; part of proposal A-16)
    'dist.company.state': (3, {'ADM': 'RU', 'SUP': 'RU'}),
    'dist.distributor.day': (3, {'ADM': 'CRUD', 'SUP': 'CRUD', 'WHK': 'CRU', 'READ': 'R', 'DST': 'R'}),
    'dist.distributor.day.line': (3, {'ADM': 'CRUD', 'SUP': 'CRUD', 'WHK': 'CRU', 'READ': 'R', 'DST': 'R'}),
    'dist.pre.invoice': (3, {'ADM': 'RU', 'SUP': 'RU', 'READ': 'R', 'DST': 'CR'}),
    'dist.pre.invoice.line': (3, {'ADM': 'RU', 'SUP': 'RU', 'READ': 'R', 'DST': 'CR'}),
    'dist.collection': (3, {'ADM': 'RU', 'SUP': 'RU', 'READ': 'R', 'DST': 'CR'}),
    'dist.sync.log': (3, {'ADM': 'RU', 'SUP': 'RU', 'WHK': 'R', 'AUD': 'R'}),   # Step 7 built (DEC-113)
    # DEC-106 module-managed scrap reason catalog (not in the Part 08 table; ACL proposed: ADM CRUD, READ R)
    'dist.scrap.reason': (3, {'ADM': 'CRUD', 'READ': 'R'}),
    # Step 8 report models (Part 10; access per Part 09 report menus / AID-001 §4; not listed in the Part 08 table, F-S8-01)
    'dist.report.daily.stock': (3, {'READ': 'R'}),
    'dist.report.van.stock': (3, {'ADM': 'R', 'SUP': 'R', 'WHK': 'R', 'AUD': 'R'}),
    'dist.report.retailer.aging': (3, {'ADM': 'R', 'SUP': 'R', 'CSH': 'R', 'ACC': 'R', 'AUD': 'R'}),
    'dist.report.sales': (3, {'ADM': 'R', 'SUP': 'R', 'ACC': 'R', 'AUD': 'R'}),
    'dist.report.damaged': (3, {'ADM': 'R', 'SUP': 'R', 'WHK': 'R', 'ACC': 'R', 'AUD': 'R'}),
}

# Cells of an otherwise enforced row that come later (Q-04: DST retailer create needs D5, Step 7)
ACL_DEFERRED_CELLS = {}   # the DST retailer create of Q-04 / D5 is built (DEC-113 P-12)

# Transient models of the module (§8.2.1 wizards W-01 … W-08 come with their steps).
ACL_WIZARD = {
    'dist.settings.wizard': (1, {'ADM': 'CRUD'}),  # FR-SET-01 / SE-01 (DEC-101 D1)
    'dist.distributor.account.wizard': (2, {'ADM': 'CRUD'}),  # W-07 (+ standard Access Rights, F-S1-02)
    'dist.device.block.wizard': (2, {'ADM': 'CRUD'}),  # SM-09-T04 reason entry
    'dist.topup.wizard': (3, {'ADM': 'CRUD', 'WHK': 'CRUD'}),        # W-01
    'dist.topup.wizard.line': (3, {'ADM': 'CRUD', 'WHK': 'CRUD'}),
    'dist.stock.done.wizard': (3, {'ADM': 'CRUD', 'WHK': 'CRUD'}),   # SM-02-A1 G4 confirmation
    'dist.vehicle.reassign.wizard': (3, {'ADM': 'CRUD'}),
    'dist.vehicle.reassign.wizard.line': (3, {'ADM': 'CRUD'}),         # W-02 handover count lines
    'dist.van.count.wizard': (3, {'ADM': 'CRUD', 'WHK': 'CRUD'}),        # FR-STK-01 apply (SE-06, gated)
    'dist.van.count.wizard.line': (3, {'ADM': 'CRUD', 'WHK': 'CRUD'}),           # W-02 (zero stock; handover gated A-17)
    'dist.cash.approve.wizard': (3, {'ADM': 'CRUD', 'SUP': 'CRUD'}),  # W-03 (Step 5, built)
    'dist.pre.invoice.cancel.wizard': (3, {'ADM': 'CRUD', 'SUP': 'CRUD'}),  # W-04
    'dist.retailer.reject.wizard': (3, {'ADM': 'CRUD', 'SUP': 'CRUD'}),  # W-05 (Deactivate and Merge, DEC-115)
    'dist.correction.wizard': (3, {'ADM': 'CRUD', 'SUP': 'CRUD', 'WHK': 'CRUD', 'ACC': 'CRUD'}),  # W-06 (DEC-115)
    'dist.collection.cancel.wizard': (3, {'ADM': 'CRUD', 'SUP': 'CRUD'}),  # W-08
    'dist.device.release.wizard': (3, {'ADM': 'CRUD'}),  # FR-DEV-05 Release phone (DEC-113)
    'dist.start.closing.wizard': (3, {'ADM': 'CRUD', 'SUP': 'CRUD', 'WHK': 'CRUD'}),  # FR-DDY-05 confirmation
}

# module ACL rows for standard groups: (model, group xml name, perms)
ACL_STANDARD_GROUP = [('dist.company.state', 'group_erp_manager', 'C'),   # created with each company
                      ('dist.login.attempt', 'group_system', 'R')]        # M-20 system-only (DEC-113)

# §8.2.2 standard models: READ gets R only (all Step 1).
ACL_STANDARD_READ = ['stock.picking', 'stock.move', 'stock.move.line', 'stock.scrap', 'stock.quant',
                     'stock.location', 'stock.warehouse', 'sale.order', 'sale.order.line',
                     'account.payment', 'product.packaging']

# §8.3 record rules: id -> (step, model, groups or 'global', perms, domain)
_COMPANY = "['|', ('company_id', '=', False), ('company_id', 'in', company_ids)]"
_OWN = "[('distributor_id.user_id', '=', user.id)]"
RULES = {
    'RR-01/dist.warehouse.config': (1, 'dist.warehouse.config', 'global', 'rwcu', _COMPANY),
    'RR-04d': (1, 'dist.warehouse.config', {'WHK', 'CSH', 'SUP'}, 'rwcu',
               "[('warehouse_id', 'in', user.dist_allowed_warehouse_ids.ids)]"),
    'RR-05/dist.warehouse.config': (1, 'dist.warehouse.config', {'ADM', 'ACC'}, 'rwcu', "[(1, '=', 1)]"),
    'RR-05r/dist.warehouse.config': (1, 'dist.warehouse.config', {'AUD'}, 'r', "[(1, '=', 1)]"),
    'RR-01/dist.region': (2, 'dist.region', 'global', 'rwcu', _COMPANY),
    'RR-01/dist.retailer': (2, 'dist.retailer', 'global', 'rwcu', _COMPANY),
    'RR-01/dist.distributor': (2, 'dist.distributor', 'global', 'rwcu', _COMPANY),
    'RR-01/dist.vehicle': (2, 'dist.vehicle', 'global', 'rwcu', _COMPANY),
    'RR-01/dist.assignment.history': (2, 'dist.assignment.history', 'global', 'rwcu', _COMPANY),
    'RR-01/dist.load.template': (2, 'dist.load.template', 'global', 'rwcu', _COMPANY),
    'RR-01/dist.load.template.line': (2, 'dist.load.template.line', 'global', 'rwcu', _COMPANY),
    'RR-01/dist.device': (2, 'dist.device', 'global', 'rwcu', _COMPANY),
    'RR-01/dist.cash.reason': (2, 'dist.cash.reason', 'global', 'rwcu', _COMPANY),
    'RR-01/dist.cancel.reason': (2, 'dist.cancel.reason', 'global', 'rwcu', _COMPANY),
    'RR-01/dist.business.day': (3, 'dist.business.day', 'global', 'rwcu', _COMPANY),
    'RR-01/dist.distributor.day': (3, 'dist.distributor.day', 'global', 'rwcu', _COMPANY),
    'RR-01/dist.distributor.day.line': (3, 'dist.distributor.day.line', 'global', 'rwcu', _COMPANY),
    'RR-01/dist.scrap.reason': (3, 'dist.scrap.reason', 'global', 'rwcu', _COMPANY),
    'RR-01/dist.company.state': (3, 'dist.company.state', 'global', 'rw', "[('company_id', 'in', company_ids)]"),
    'RR-01/dist.sync.log': (3, 'dist.sync.log', 'global', 'rwcu', _COMPANY),   # ISSUE-26 resolved (DEC-113)
    'RR-01/later dist.* models': (4, '*', 'global', 'rwcu', None),
    'RR-02a': (2, 'dist.distributor', {'DST'}, 'rwcu', "[('user_id', '=', user.id)]"),
    'RR-02b/dist.distributor.day': (3, 'dist.distributor.day', {'DST'}, 'rwcu', "[('distributor_id.user_id', '=', user.id)]"),
    'RR-02b/dist.distributor.day.line': (3, 'dist.distributor.day.line', {'DST'}, 'rwcu', "[('distributor_day_id.distributor_id.user_id', '=', user.id)]"),
    'RR-01/dist.pre.invoice': (3, 'dist.pre.invoice', 'global', 'rwcu', _COMPANY),
    'RR-02b/dist.pre.invoice': (3, 'dist.pre.invoice', {'DST'}, 'rwcu', "[('distributor_id.user_id', '=', user.id)]"),
    'RR-04a/dist.pre.invoice': (3, 'dist.pre.invoice', {'WHK', 'CSH', 'SUP'}, 'rwcu', "[('warehouse_id', 'in', user.dist_allowed_warehouse_ids.ids)]"),
    'RR-05/dist.pre.invoice': (3, 'dist.pre.invoice', {'ADM', 'ACC'}, 'rwcu', "[(1, '=', 1)]"),
    'RR-05r/dist.pre.invoice': (3, 'dist.pre.invoice', {'AUD'}, 'r', "[(1, '=', 1)]"),
    'RR-01/dist.pre.invoice.line': (3, 'dist.pre.invoice.line', 'global', 'rwcu', _COMPANY),
    'RR-02b/dist.pre.invoice.line': (3, 'dist.pre.invoice.line', {'DST'}, 'rwcu', "[('pre_invoice_id.distributor_id.user_id', '=', user.id)]"),
    'RR-04a/dist.pre.invoice.line': (3, 'dist.pre.invoice.line', {'WHK', 'CSH', 'SUP'}, 'rwcu', "[('warehouse_id', 'in', user.dist_allowed_warehouse_ids.ids)]"),
    'RR-05/dist.pre.invoice.line': (3, 'dist.pre.invoice.line', {'ADM', 'ACC'}, 'rwcu', "[(1, '=', 1)]"),
    'RR-05r/dist.pre.invoice.line': (3, 'dist.pre.invoice.line', {'AUD'}, 'r', "[(1, '=', 1)]"),
    'RR-01/dist.collection': (3, 'dist.collection', 'global', 'rwcu', _COMPANY),
    'RR-02b/dist.collection': (3, 'dist.collection', {'DST'}, 'rwcu', "[('distributor_id.user_id', '=', user.id)]"),
    'RR-04a/dist.collection': (3, 'dist.collection', {'WHK', 'CSH', 'SUP'}, 'rwcu', "[('warehouse_id', 'in', user.dist_allowed_warehouse_ids.ids)]"),
    'RR-05/dist.collection': (3, 'dist.collection', {'ADM', 'ACC'}, 'rwcu', "[(1, '=', 1)]"),
    'RR-05r/dist.collection': (3, 'dist.collection', {'AUD'}, 'r', "[(1, '=', 1)]"),
    'RR-02c': (2, 'dist.vehicle', {'DST'}, 'r', _OWN),
    'RR-02d': (2, 'dist.device', {'DST'}, 'r', _OWN),
    'RR-02e': (2, 'dist.region', {'DST'}, 'r', "[('id', 'in', user.dist_distributor_ids.region_id.ids)]"),
    # RR-03 perms read now; create with the DST create ACL (Q-04 / D5, Step 7)
    'RR-03': (2, 'dist.retailer', {'DST'}, 'r',
              "['|', ('region_id', 'in', user.dist_distributor_ids.region_id.ids), '&', "
              "('created_by_distributor_id.user_id', '=', user.id), ('approval_state', '=', 'to_approve')]"),
    'RR-04a/dist.distributor.day': (3, 'dist.distributor.day', {'WHK', 'CSH', 'SUP'}, 'rwcu', "[('warehouse_id', 'in', user.dist_allowed_warehouse_ids.ids)]"),
    'RR-04a/dist.distributor.day.line': (3, 'dist.distributor.day.line', {'WHK', 'CSH', 'SUP'}, 'rwcu', "[('warehouse_id', 'in', user.dist_allowed_warehouse_ids.ids)]"),
    'RR-04b': (2, 'dist.vehicle', {'WHK', 'CSH', 'SUP'}, 'rwcu', "[('home_warehouse_id', 'in', user.dist_allowed_warehouse_ids.ids)]"),
    'RR-04c': (2, 'dist.distributor', {'WHK', 'CSH', 'SUP'}, 'rwcu',
               "['|', ('vehicle_id', '=', False), ('home_warehouse_id', 'in', user.dist_allowed_warehouse_ids.ids)]"),
    # Step 6 (built in assignment 21; step 3 = "enforced in the current build", as for RR-04f). The has_group prefix
    # is the proposed editorial amendment E6-05 (rules evaluable during partial registry loads).
    'RR-04e-r/sale.order': (3, 'sale.order', 'global', 'r', "[(1, '=', 1)] if not user.has_group('dist_van_sales.group_dist_read') or not user.dist_scoped_read else ['|', ('dist_is_day_so', '=', False), ('warehouse_id', 'in', user.dist_allowed_warehouse_ids.ids)]"),
    'RR-04e-w/sale.order': (3, 'sale.order', 'global', 'wcu', "[(1, '=', 1)] if not user.has_group('dist_van_sales.group_dist_read') or not user.dist_scoped_write else ['|', ('dist_is_day_so', '=', False), ('warehouse_id', 'in', user.dist_allowed_warehouse_ids.ids)]"),
    'RR-04e-r/sale.order.line': (3, 'sale.order.line', 'global', 'r', "[(1, '=', 1)] if not user.has_group('dist_van_sales.group_dist_read') or not user.dist_scoped_read else ['|', ('order_id.dist_is_day_so', '=', False), ('order_id.warehouse_id', 'in', user.dist_allowed_warehouse_ids.ids)]"),
    'RR-04e-w/sale.order.line': (3, 'sale.order.line', 'global', 'wcu', "[(1, '=', 1)] if not user.has_group('dist_van_sales.group_dist_read') or not user.dist_scoped_write else ['|', ('order_id.dist_is_day_so', '=', False), ('order_id.warehouse_id', 'in', user.dist_allowed_warehouse_ids.ids)]"),
    # Step 5 (built in this increment; the step numbers of this table mark "enforced in the current build")
    'RR-04f-r': (3, 'account.payment', 'global', 'r', "[(1, '=', 1)] if not user.dist_scoped_read else ['|', ('dist_payment_kind', '=', False), ('dist_warehouse_id', 'in', user.dist_allowed_warehouse_ids.ids)]"),
    'RR-04f-w': (3, 'account.payment', 'global', 'wcu', "[(1, '=', 1)] if not user.dist_scoped_write else ['|', ('dist_payment_kind', '=', False), ('dist_warehouse_id', 'in', user.dist_allowed_warehouse_ids.ids)]"),
    'RR-05/dist.vehicle': (2, 'dist.vehicle', {'ADM', 'ACC'}, 'rwcu', "[(1, '=', 1)]"),
    'RR-05r/dist.vehicle': (2, 'dist.vehicle', {'AUD'}, 'r', "[(1, '=', 1)]"),
    'RR-05/dist.distributor': (2, 'dist.distributor', {'ADM', 'ACC'}, 'rwcu', "[(1, '=', 1)]"),
    'RR-05r/dist.distributor': (2, 'dist.distributor', {'AUD'}, 'r', "[(1, '=', 1)]"),
    'RR-05/dist.distributor.day': (3, 'dist.distributor.day', {'ADM', 'ACC'}, 'rwcu', "[(1, '=', 1)]"),
    'RR-05r/dist.distributor.day': (3, 'dist.distributor.day', {'AUD'}, 'r', "[(1, '=', 1)]"),
    'RR-05/dist.distributor.day.line': (3, 'dist.distributor.day.line', {'ADM', 'ACC'}, 'rwcu', "[(1, '=', 1)]"),
    'RR-05r/dist.distributor.day.line': (3, 'dist.distributor.day.line', {'AUD'}, 'r', "[(1, '=', 1)]"),
    # Step 8 report rules (Part 10 header: equivalent scope to RR-01 / RR-04a / RR-05 / RR-05r; F-S8-01)
    'RPT-company/dist.report.daily.stock': (3, 'dist.report.daily.stock', 'global', 'r', "[('company_id', 'in', company_ids)]"),
    'RPT-scope/dist.report.daily.stock': (3, 'dist.report.daily.stock', 'global', 'r', "[(1, '=', 1)] if not user.dist_scoped_read else [('warehouse_id', 'in', user.dist_allowed_warehouse_ids.ids)]"),
    'RPT-company/dist.report.van.stock': (3, 'dist.report.van.stock', 'global', 'r', "[('company_id', 'in', company_ids)]"),
    'RPT-scope/dist.report.van.stock': (3, 'dist.report.van.stock', 'global', 'r', "[(1, '=', 1)] if not user.dist_scoped_read else [('warehouse_id', 'in', user.dist_allowed_warehouse_ids.ids)]"),
    'RPT-company/dist.report.retailer.aging': (3, 'dist.report.retailer.aging', 'global', 'r', "[('company_id', 'in', company_ids)]"),
    'RPT-scope/dist.report.retailer.aging': (3, 'dist.report.retailer.aging', 'global', 'r', "[(1, '=', 1)] if not user.dist_scoped_read else [('warehouse_id', 'in', user.dist_allowed_warehouse_ids.ids)]"),
    'RPT-company/dist.report.sales': (3, 'dist.report.sales', 'global', 'r', "[('company_id', 'in', company_ids)]"),
    'RPT-scope/dist.report.sales': (3, 'dist.report.sales', 'global', 'r', "[(1, '=', 1)] if not user.dist_scoped_read else [('warehouse_id', 'in', user.dist_allowed_warehouse_ids.ids)]"),
    'RPT-company/dist.report.damaged': (3, 'dist.report.damaged', 'global', 'r', "[('company_id', 'in', company_ids)]"),
    'RPT-scope/dist.report.damaged': (3, 'dist.report.damaged', 'global', 'r', "[(1, '=', 1)] if not user.dist_scoped_read else [('warehouse_id', 'in', user.dist_allowed_warehouse_ids.ids)]"),
    'RR-05/RR-04a later models': (4, 'RR-04a models', {'ADM', 'ACC'}, 'rwcu', None),
    'RR-05r/RR-04a later models': (4, 'RR-04a models', {'AUD'}, 'r', None),
}

# §8.5 action rights enforced so far (others come with their models).
ACTIONS_STEP1 = {
    'dist.warehouse.config.action_initialize': {'ADM'},  # FR-SET-03 / SE-02
    'dist.settings.wizard.action_save': {'ADM'},          # FR-SET-01 / SE-01
    'dist.retailer.action_approve': {'ADM', 'SUP'},       # SM-07-T03 / FR-RET-05
    'dist.retailer.action_reject (W-05 Deactivate)': {'ADM', 'SUP'},  # SM-07-T05 / FR-RET-06
    'dist.distributor.account.wizard.action_create_account': {'ADM+ACCESS_RIGHTS'},  # W-07 / SM-08-T01
    'dist.distributor.action_deactivate': {'ADM+ACCESS_RIGHTS'},                     # SM-08-T03
    'dist.distributor.action_reactivate': {'ADM+ACCESS_RIGHTS'},                     # SM-08-T04
    'dist.device.action_approve': {'ADM'},               # SM-09-T03
    'dist.device._dist_block': {'ADM'},                  # SM-09-T04
    'dist.device.action_unblock': {'ADM'},               # SM-09-T05
    'dist.business.day.action_open_today': {'ADM', 'SUP'},          # SM-01-T01
    'dist.distributor.day.action_discard': {'ADM', 'SUP'},          # SM-02-T11
    'dist.topup.wizard.action_confirm': {'ADM', 'WHK'},             # W-01 / FR-LD-05
    'stock.picking.button_validate (distribution kind)': {'ADM', 'WHK'},  # FR-SEC-04
    'stock.scrap.action_validate (van)': {'ADM', 'SUP'},            # FR-STK-06
    'dist.vehicle.action_open_reassign / W-02 action_confirm': {'ADM'},  # FR-VEH-05, L-ACT-17
    'dist.vehicle archive / home warehouse change': {'ADM'},        # FR-VEH-03/04 (FLD-05)
    'dist.distributor.day.action_return_to_wh': {'ADM', 'WHK'},     # FR-STK-03
    'dist.distributor.day.action_report_damaged': {'ADM', 'SUP', 'WHK'},  # FR-STK-05
    'dist.distributor.day.action_stock_done': {'ADM', 'WHK'},       # SM-02-A1 / FR-DDY-07
    'dist.vehicle/day action_count_van (standard Physical Inventory)': {'ADM', 'WHK'},  # FR-STK-01
    'dist.distributor.day.action_start_closing': {'ADM', 'SUP', 'WHK'},  # SM-02-T02
    'dist.distributor.day.action_reopen_stock': {'ADM', 'WHK'},          # SM-02-A2
    'dist.pre.invoice.action_cancel (W-04)': {'ADM', 'SUP'},             # SM-03-T05/T06
    'dist.collection.action_cancel (W-08)': {'ADM', 'SUP'},              # SM-05-T04
    'dist.distributor.day.action_register_handover / _collections': {'CSH', 'ACC'},  # FR-CSH-01, FR-COL-03
    'dist.distributor.day.action_approve_cash (W-03)': {'ADM', 'SUP'},  # SM-02-A3 / FR-CSH-06
    'account.payment post / reset / cancel (distribution kind)': {'CSH', 'ACC'},  # SM-10, DEC-109 (posting gated)
}
ACTIONS_LATER = {
    # Report lines only (test_acl_deferred_rows_listed); state on the final candidate 17.0.1.15.x (2026-11-27)
    'distribution payment posting (SE-19/SE-20)': 'released (R-01, b1f4679)',
    'dist.retailer.action_reject (W-05) Merge mode': 'built (DEC-115 D-17)',
    'W-02 handover count (FR-VEH-08)': 'released (VAN_COUNT_APPLY_ENABLED, 38de749)',
    'van count apply (FR-STK-01, SE-06)': 'released (VAN_COUNT_APPLY_ENABLED, 38de749)',
    'dist.vehicle archive with distributor / non-posted days': 'refused, approved wording (DEC-107 Q-VF-03)',
    'dist.business.day.action_close': 'released (DIST_BD_CLOSE_ENABLED, DEC-111)',
    'pre-invoice / collection creation (INT-API-12/14)': 'built (Step 7 API, DEC-113)',
}
