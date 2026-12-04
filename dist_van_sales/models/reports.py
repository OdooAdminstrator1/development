"""Step 8 (Part 10): read-only SQL-view report models (RPT-01, RPT-02, RPT-04, RPT-05, RPT-06).

Each model is ``_auto = False`` over a ``CREATE OR REPLACE VIEW`` (Part 10 header; the only raw SQL besides row
locks, allowed by ``TestStatic.test_no_raw_sql_writes`` for view DDL). Every row carries ``company_id`` and
``warehouse_id``; the global rules in ``security/report_security.xml`` give the same scope as RR-01 / RR-04a / RR-05 /
RR-05r on the source records (scoped roles see only their allowed warehouses). Quantities are in the product base
UoM, amounts in the distribution currency (RPT-08). RPT-03 is a list/pivot on ``dist.distributor.day`` (views only).
No report writes anything and none needs an elevated read.
"""
from odoo import api, fields, models, tools

BUCKETS = [('0_7', '0–7'), ('8_15', '8–15'), ('16_30', '16–30'), ('31_60', '31–60'), ('60_plus', '> 60')]

# base-UoM quantity of a stock move / scrap row: qty / uom.factor * product_uom.factor (same category)
_MOVE_BASE_QTY = 'm.quantity / mu.factor * pu.factor'


class _DistReportMixin(models.AbstractModel):
    _name = 'dist.report.mixin'
    _description = 'Distribution report (SQL view)'
    _auto = False

    def _dist_query(self):
        raise NotImplementedError

    # The views read other tables: pending ORM writes of the request must reach the database first.
    @api.model
    def _search(self, *args, **kwargs):
        self.env.flush_all()
        return super()._search(*args, **kwargs)

    @api.model
    def _read_group(self, *args, **kwargs):
        self.env.flush_all()
        return super()._read_group(*args, **kwargs)

    def init(self):
        if self._abstract:
            return
        tools.drop_view_if_exists(self.env.cr, self._table)
        self.env.cr.execute('CREATE OR REPLACE VIEW %s AS (%s)' % (self._table, self._dist_query()))


class DistReportDailyStock(models.Model):
    """RPT-01 Daily Distribution Report, stock part (Part 10 §10.2): grain distributor-day × product."""
    _name = 'dist.report.daily.stock'
    _inherit = 'dist.report.mixin'
    _auto = False
    _description = 'Daily distribution report (stock)'
    _order = 'business_day_id desc, warehouse_id, distributor_id, product_id'
    _rec_name = 'product_id'

    business_day_id = fields.Many2one('dist.business.day', readonly=True, string='Business Day')
    distributor_day_id = fields.Many2one('dist.distributor.day', readonly=True, string='Distributor-day')
    warehouse_id = fields.Many2one('stock.warehouse', readonly=True)
    distributor_id = fields.Many2one('dist.distributor', readonly=True)
    vehicle_id = fields.Many2one('dist.vehicle', readonly=True)
    product_id = fields.Many2one('product.product', readonly=True)
    uom_id = fields.Many2one('uom.uom', readonly=True, string='UoM')
    day_state = fields.Selection([('open', 'Open'), ('closing', 'Closing'), ('pending', 'Pending'), ('cleared', 'Cleared'),
                                  ('posted', 'Posted')], readonly=True, string='Day state')
    opening_qty = fields.Float('Opening', readonly=True, digits='Product Unit of Measure')
    loaded_qty = fields.Float('Loaded', readonly=True, digits='Product Unit of Measure')
    distributed_qty = fields.Float('Distributed', readonly=True, digits='Product Unit of Measure')
    returned_qty = fields.Float('Returned', readonly=True, digits='Product Unit of Measure')
    damaged_qty = fields.Float('Damaged/Lost', readonly=True, digits='Product Unit of Measure')
    count_adjustment_qty = fields.Float('Count adjustment', readonly=True, digits='Product Unit of Measure')
    kept_qty = fields.Float('Kept', readonly=True, digits='Product Unit of Measure',
                            help='Empty until Stock done; returns and damages validated after Stock done are deducted.')
    difference_qty = fields.Float('Difference', readonly=True, digits='Product Unit of Measure',
                                  help='Informational (BR-36): opening + loaded + count adjustment − distributed − returned − '
                                       'damaged − kept; empty until Stock done.')
    company_id = fields.Many2one('res.company', readonly=True)

    def _dist_query(self):
        return """
WITH days AS (
    SELECT d.id AS day_id, d.business_day_id, d.warehouse_id, d.distributor_id, d.vehicle_id, d.vehicle_location_id AS loc,
           d.company_id, d.state, d.closing_started_on, d.stock_done, d.stock_done_on
      FROM dist_distributor_day d
), base_uom AS (
    SELECT pp.id AS product_id, pt.uom_id, pu.factor AS pfactor
      FROM product_product pp JOIN product_template pt ON pt.id = pp.product_tmpl_id JOIN uom_uom pu ON pu.id = pt.uom_id
), mv AS (
    SELECT p.dist_distributor_day_id AS day_id, m.product_id, p.dist_transfer_kind AS kind, m.date,
           m.quantity / mu.factor * bu.pfactor AS qty
      FROM stock_move m
      JOIN stock_picking p ON p.id = m.picking_id
      JOIN uom_uom mu ON mu.id = m.product_uom
      JOIN base_uom bu ON bu.product_id = m.product_id
     WHERE m.state = 'done' AND p.dist_distributor_day_id IS NOT NULL AND p.dist_transfer_kind IN ('load', 'return')
), sc AS (
    SELECT s.dist_distributor_day_id AS day_id, s.product_id, s.date_done AS date, s.scrap_qty / su.factor * bu.pfactor AS qty
      FROM stock_scrap s JOIN uom_uom su ON su.id = s.product_uom_id JOIN base_uom bu ON bu.product_id = s.product_id
     WHERE s.state = 'done' AND s.dist_distributor_day_id IS NOT NULL
), inv AS (
    SELECT d.day_id, m.product_id,
           SUM(CASE WHEN m.location_dest_id = d.loc THEN 1 ELSE -1 END * m.quantity / mu.factor * bu.pfactor) AS qty
      FROM stock_move m
      JOIN days d ON (m.location_dest_id = d.loc OR m.location_id = d.loc)
      JOIN uom_uom mu ON mu.id = m.product_uom
      JOIN base_uom bu ON bu.product_id = m.product_id
     WHERE m.state = 'done' AND m.is_inventory AND d.closing_started_on IS NOT NULL AND m.date >= d.closing_started_on
       AND (d.stock_done_on IS NULL OR m.date <= d.stock_done_on)
     GROUP BY d.day_id, m.product_id
), sold AS (
    SELECT pi.distributor_day_id AS day_id, l.product_id, SUM(l.qty_base) AS qty
      FROM dist_pre_invoice_line l JOIN dist_pre_invoice pi ON pi.id = l.pre_invoice_id
     WHERE pi.state != 'cancelled'
     GROUP BY pi.distributor_day_id, l.product_id
), keys AS (
    SELECT distributor_day_id AS day_id, product_id FROM dist_distributor_day_line
    UNION SELECT day_id, product_id FROM mv
    UNION SELECT day_id, product_id FROM sc
    UNION SELECT day_id, product_id FROM inv
    UNION SELECT day_id, product_id FROM sold
), agg AS (
    SELECT k.day_id, k.product_id,
           COALESCE(dl.opening_qty, 0) AS opening_qty,
           COALESCE((SELECT SUM(qty) FROM mv WHERE mv.day_id = k.day_id AND mv.product_id = k.product_id AND kind = 'load'), 0) AS loaded_qty,
           COALESCE((SELECT qty FROM sold WHERE sold.day_id = k.day_id AND sold.product_id = k.product_id), 0) AS distributed_qty,
           COALESCE((SELECT SUM(qty) FROM mv WHERE mv.day_id = k.day_id AND mv.product_id = k.product_id AND kind = 'return'), 0) AS returned_qty,
           COALESCE((SELECT SUM(qty) FROM sc WHERE sc.day_id = k.day_id AND sc.product_id = k.product_id), 0) AS damaged_qty,
           COALESCE((SELECT qty FROM inv WHERE inv.day_id = k.day_id AND inv.product_id = k.product_id), 0) AS count_adjustment_qty,
           CASE WHEN d.stock_done THEN COALESCE(dl.kept_qty, 0)
                - COALESCE((SELECT SUM(qty) FROM mv WHERE mv.day_id = k.day_id AND mv.product_id = k.product_id
                            AND kind = 'return' AND mv.date > d.stock_done_on), 0)
                - COALESCE((SELECT SUM(qty) FROM sc WHERE sc.day_id = k.day_id AND sc.product_id = k.product_id
                            AND sc.date > d.stock_done_on), 0) END AS kept_qty
      FROM keys k
      JOIN days d ON d.day_id = k.day_id
      LEFT JOIN dist_distributor_day_line dl ON dl.distributor_day_id = k.day_id AND dl.product_id = k.product_id
)
SELECT row_number() OVER (ORDER BY a.day_id, a.product_id) AS id,
       d.business_day_id, a.day_id AS distributor_day_id, d.warehouse_id, d.distributor_id, d.vehicle_id, a.product_id,
       bu.uom_id, d.state AS day_state, d.company_id,
       a.opening_qty, a.loaded_qty, a.distributed_qty, a.returned_qty, a.damaged_qty, a.count_adjustment_qty, a.kept_qty,
       CASE WHEN a.kept_qty IS NULL THEN NULL
            ELSE a.opening_qty + a.loaded_qty + a.count_adjustment_qty - a.distributed_qty - a.returned_qty
                 - a.damaged_qty - a.kept_qty END AS difference_qty
  FROM agg a JOIN days d ON d.day_id = a.day_id JOIN base_uom bu ON bu.product_id = a.product_id
"""


class DistReportVanStock(models.Model):
    """RPT-02 Van Stock per Vehicle (Part 10 §10.3): grain vehicle × product. Same rule as
    ``dist.vehicle._dist_available_for_sale``: sold quantities of non-posted days whose sold transfer is not done."""
    _name = 'dist.report.van.stock'
    _inherit = 'dist.report.mixin'
    _auto = False
    _description = 'Van stock per vehicle'
    _order = 'warehouse_id, vehicle_id, product_id'
    _rec_name = 'product_id'

    warehouse_id = fields.Many2one('stock.warehouse', readonly=True)
    vehicle_id = fields.Many2one('dist.vehicle', readonly=True)
    distributor_id = fields.Many2one('dist.distributor', readonly=True)
    product_id = fields.Many2one('product.product', readonly=True)
    uom_id = fields.Many2one('uom.uom', readonly=True, string='UoM')
    on_hand_qty = fields.Float('On hand', readonly=True, digits='Product Unit of Measure')
    sold_not_transferred_qty = fields.Float('Sold not transferred', readonly=True, digits='Product Unit of Measure')
    available_qty = fields.Float('Available for sale', readonly=True, digits='Product Unit of Measure')
    company_id = fields.Many2one('res.company', readonly=True)
    cost_currency_id = fields.Many2one(related='company_id.currency_id', string='Cost currency')
    value = fields.Monetary('Value', currency_field='cost_currency_id', compute='_compute_value',
                            help='On hand × product cost (company currency), as the caller reads the product cost.')

    @api.depends('on_hand_qty', 'product_id')
    def _compute_value(self):
        for row in self:
            row.value = row.on_hand_qty * row.product_id.with_company(row.company_id).standard_price

    def _dist_query(self):
        return """
WITH vans AS (
    SELECT v.id AS vehicle_id, v.home_warehouse_id AS warehouse_id, v.distributor_id, v.company_id, l.parent_path
      FROM dist_vehicle v JOIN stock_location l ON l.id = v.location_id
), onhand AS (
    SELECT vans.vehicle_id, q.product_id, SUM(q.quantity) AS qty
      FROM stock_quant q JOIN stock_location ql ON ql.id = q.location_id
      JOIN vans ON ql.parent_path LIKE vans.parent_path || '%'
     GROUP BY vans.vehicle_id, q.product_id
), sold AS (
    SELECT d.vehicle_id, l.product_id, SUM(l.qty_base) AS qty
      FROM dist_pre_invoice_line l
      JOIN dist_pre_invoice pi ON pi.id = l.pre_invoice_id
      JOIN dist_distributor_day d ON d.id = pi.distributor_day_id
     WHERE pi.state != 'cancelled' AND d.state != 'posted'
       AND NOT EXISTS (SELECT 1 FROM stock_picking p WHERE p.dist_distributor_day_id = d.id
                        AND p.dist_transfer_kind = 'sold' AND p.state = 'done')
     GROUP BY d.vehicle_id, l.product_id
), keys AS (
    SELECT vehicle_id, product_id FROM onhand UNION SELECT vehicle_id, product_id FROM sold
)
SELECT row_number() OVER (ORDER BY k.vehicle_id, k.product_id) AS id,
       vans.warehouse_id, k.vehicle_id, vans.distributor_id, k.product_id, pt.uom_id, vans.company_id,
       COALESCE(o.qty, 0) AS on_hand_qty, COALESCE(s.qty, 0) AS sold_not_transferred_qty,
       COALESCE(o.qty, 0) - COALESCE(s.qty, 0) AS available_qty
  FROM keys k
  JOIN vans ON vans.vehicle_id = k.vehicle_id
  JOIN product_product pp ON pp.id = k.product_id
  JOIN product_template pt ON pt.id = pp.product_tmpl_id
  LEFT JOIN onhand o ON o.vehicle_id = k.vehicle_id AND o.product_id = k.product_id
  LEFT JOIN sold s ON s.vehicle_id = k.vehicle_id AND s.product_id = k.product_id
 WHERE COALESCE(o.qty, 0) != 0 OR COALESCE(s.qty, 0) != 0
"""


class DistReportRetailerAging(models.Model):
    """RPT-04 Retailer Open Balances with Aging (Part 10 §10.5, SDD-20): grain open pre-invoice. Age is counted
    from the Business Day date to the database server's current date (ISSUE-25 timezone basis open)."""
    _name = 'dist.report.retailer.aging'
    _inherit = 'dist.report.mixin'
    _auto = False
    _description = 'Retailer open balances with aging'
    _order = 'age_days desc, pre_invoice_id'
    _rec_name = 'pre_invoice_id'

    retailer_id = fields.Many2one('dist.retailer', readonly=True)
    region_id = fields.Many2one('dist.region', readonly=True)
    distributor_id = fields.Many2one('dist.distributor', readonly=True)
    pre_invoice_id = fields.Many2one('dist.pre.invoice', readonly=True)
    business_day_id = fields.Many2one('dist.business.day', readonly=True, string='Business Day')
    bd_date = fields.Date('BD date', readonly=True)
    warehouse_id = fields.Many2one('stock.warehouse', readonly=True)
    currency_id = fields.Many2one('res.currency', readonly=True)
    amount_total = fields.Monetary('Total', readonly=True)
    amount_paid_at_sale = fields.Monetary('Paid at sale', readonly=True)
    amount_collected = fields.Monetary('Collected', readonly=True)
    amount_due = fields.Monetary('Due', readonly=True)
    age_days = fields.Integer('Age (days)', readonly=True)
    bucket = fields.Selection(BUCKETS, readonly=True)
    retailer_active = fields.Boolean('Retailer active', readonly=True)
    retailer_state = fields.Selection([('to_approve', 'To approve'), ('approved', 'Approved'), ('rejected', 'Rejected')],
                                      readonly=True, string='Retailer approval')
    company_id = fields.Many2one('res.company', readonly=True)

    def _dist_query(self):
        return """
SELECT pi.id AS id, pi.retailer_id, pi.region_id, pi.distributor_id, pi.id AS pre_invoice_id, pi.business_day_id,
       bd.date AS bd_date, pi.warehouse_id, pi.currency_id, pi.company_id,
       pi.amount_total, pi.amount_paid_at_sale, pi.amount_collected, pi.amount_due,
       (CURRENT_DATE - bd.date) AS age_days,
       CASE WHEN CURRENT_DATE - bd.date <= 7 THEN '0_7' WHEN CURRENT_DATE - bd.date <= 15 THEN '8_15'
            WHEN CURRENT_DATE - bd.date <= 30 THEN '16_30' WHEN CURRENT_DATE - bd.date <= 60 THEN '31_60'
            ELSE '60_plus' END AS bucket,
       r.active AS retailer_active, r.approval_state AS retailer_state
  FROM dist_pre_invoice pi
  JOIN dist_business_day bd ON bd.id = pi.business_day_id
  JOIN dist_retailer r ON r.id = pi.retailer_id
 WHERE pi.state != 'cancelled' AND pi.amount_due > 0
"""


class DistReportSales(models.Model):
    """RPT-05 Sales Analysis (Part 10 §10.6): grain non-cancelled pre-invoice line."""
    _name = 'dist.report.sales'
    _inherit = 'dist.report.mixin'
    _auto = False
    _description = 'Sales analysis'
    _order = 'date_sale desc, id'
    _rec_name = 'pre_invoice_id'

    business_day_id = fields.Many2one('dist.business.day', readonly=True, string='Business Day')
    date_sale = fields.Datetime('Sale date', readonly=True)
    warehouse_id = fields.Many2one('stock.warehouse', readonly=True)
    distributor_id = fields.Many2one('dist.distributor', readonly=True)
    region_id = fields.Many2one('dist.region', readonly=True, help='Region snapshot of the pre-invoice.')
    retailer_id = fields.Many2one('dist.retailer', readonly=True)
    pre_invoice_id = fields.Many2one('dist.pre.invoice', readonly=True)
    product_id = fields.Many2one('product.product', readonly=True)
    categ_id = fields.Many2one('product.category', readonly=True, string='Product category')
    packaging_used = fields.Boolean('Packaging used', readonly=True)
    uom_id = fields.Many2one('uom.uom', readonly=True, string='UoM')
    currency_id = fields.Many2one('res.currency', readonly=True)
    qty_base = fields.Float('Quantity', readonly=True, digits='Product Unit of Measure')
    amount = fields.Monetary('Amount (tax incl.)', readonly=True)
    amount_untaxed = fields.Monetary('Amount untaxed', readonly=True)
    pre_invoice_count = fields.Integer('Pre-invoices', readonly=True, help='Counts each pre-invoice once.')
    company_id = fields.Many2one('res.company', readonly=True)

    def _dist_query(self):
        return """
SELECT l.id AS id, pi.business_day_id, pi.date_sale, pi.warehouse_id, pi.distributor_id, pi.region_id, pi.retailer_id,
       pi.id AS pre_invoice_id, l.product_id, pt.categ_id, (l.packaging_id IS NOT NULL) AS packaging_used, pt.uom_id,
       pi.currency_id, pi.company_id, l.qty_base, l.price_subtotal AS amount,
       CASE WHEN COALESCE(pi.amount_total, 0) = 0 THEN 0
            ELSE l.price_subtotal * pi.amount_untaxed / pi.amount_total END AS amount_untaxed,
       CASE WHEN row_number() OVER (PARTITION BY pi.id ORDER BY l.id) = 1 THEN 1 ELSE 0 END AS pre_invoice_count
  FROM dist_pre_invoice_line l
  JOIN dist_pre_invoice pi ON pi.id = l.pre_invoice_id
  JOIN product_product pp ON pp.id = l.product_id
  JOIN product_template pt ON pt.id = pp.product_tmpl_id
 WHERE pi.state != 'cancelled'
"""


class DistReportDamaged(models.Model):
    """RPT-06 Damaged / Lost (Part 10 §10.7): grain done scrap of a vehicle location. Scraps with several
    distribution reasons are grouped by their first reason (``reason_id``); all reasons are shown in ``reason_ids``.

    Value (DEC-115 D-18, option A): the stock valuation recorded for the scrap's stock moves, −Σ value of their
    ``stock.valuation.layer`` rows, in company currency (``stock_account`` is installed through ``sale_stock``). Later
    layers linked to those moves (e.g. the FIFO correction when stock was negative) are included; a later product
    cost change creates layers without a move and is not. A scrap without any layer has no value: ``value_state`` is
    ``unavailable`` and ``value`` is empty, never 0 or the current cost."""
    _name = 'dist.report.damaged'
    _inherit = 'dist.report.mixin'
    _auto = False
    _description = 'Damaged / lost'
    _order = 'date desc, id'
    _rec_name = 'scrap_id'

    scrap_id = fields.Many2one('stock.scrap', readonly=True)
    date = fields.Datetime(readonly=True)
    business_day_id = fields.Many2one('dist.business.day', readonly=True, string='Business Day')
    warehouse_id = fields.Many2one('stock.warehouse', readonly=True)
    vehicle_id = fields.Many2one('dist.vehicle', readonly=True)
    distributor_id = fields.Many2one('dist.distributor', readonly=True)
    product_id = fields.Many2one('product.product', readonly=True)
    uom_id = fields.Many2one('uom.uom', readonly=True, string='UoM')
    qty = fields.Float('Quantity', readonly=True, digits='Product Unit of Measure')
    reason_id = fields.Many2one('dist.scrap.reason', readonly=True, string='First reason')
    reason_ids = fields.Many2many(related='scrap_id.dist_scrap_reason_ids', string='Distribution reasons')
    prepared_by_id = fields.Many2one('res.users', readonly=True, string='Prepared by')
    validated_by_id = fields.Many2one('res.users', readonly=True, string='Validated by',
                                      help='Last user who wrote the scrap (validation).')
    company_id = fields.Many2one('res.company', readonly=True)
    currency_id = fields.Many2one('res.currency', readonly=True, string='Company currency')
    value = fields.Monetary(readonly=True, currency_field='currency_id', string='Value')
    value_state = fields.Selection([('recorded', 'Recorded'), ('unavailable', 'Value unavailable')], readonly=True,
                                   string='Valuation')

    def _dist_query(self):
        return """
SELECT s.id AS id, s.id AS scrap_id, s.date_done AS date, s.dist_business_day_id AS business_day_id,
       c.currency_id AS currency_id,
       CASE WHEN val.layers > 0 THEN val.value END AS value,
       CASE WHEN val.layers > 0 THEN 'recorded' ELSE 'unavailable' END AS value_state,
       v.home_warehouse_id AS warehouse_id, v.id AS vehicle_id, d.distributor_id, s.product_id, pt.uom_id,
       s.scrap_qty / su.factor * pu.factor AS qty,
       (SELECT MIN(r.dist_scrap_reason_id) FROM dist_scrap_reason_stock_scrap_rel r WHERE r.stock_scrap_id = s.id) AS reason_id,
       s.create_uid AS prepared_by_id, s.write_uid AS validated_by_id, s.company_id
  FROM stock_scrap s
  JOIN stock_location sl ON sl.id = s.location_id
  JOIN dist_vehicle v ON v.id = sl.dist_vehicle_id
  LEFT JOIN dist_distributor_day d ON d.id = s.dist_distributor_day_id
  JOIN product_product pp ON pp.id = s.product_id
  JOIN product_template pt ON pt.id = pp.product_tmpl_id
  JOIN uom_uom su ON su.id = s.product_uom_id
  JOIN uom_uom pu ON pu.id = pt.uom_id
  JOIN res_company c ON c.id = s.company_id
  LEFT JOIN LATERAL (SELECT COUNT(l.id) AS layers, -SUM(l.value) AS value
                       FROM stock_move m JOIN stock_valuation_layer l ON l.stock_move_id = m.id
                      WHERE m.scrap_id = s.id) val ON TRUE
 WHERE s.state = 'done'
"""


class DistBusinessDayReport(models.Model):
    _inherit = 'dist.business.day'

    def _dist_daily_report_sections(self):
        """RPT-01 PDF data, read as the caller (record rules apply): one section per readable warehouse."""
        self.ensure_one()
        lang = self.env['res.lang']._lang_get(self.env.lang or 'en_US')
        direction = 'rtl' if lang and lang.direction == 'rtl' else 'ltr'
        days = self.env['dist.distributor.day'].search([('business_day_id', '=', self.id)], order='warehouse_id, distributor_id')
        currency = self.company_id.dist_pricelist_id.currency_id or self.company_id.currency_id
        sections = []
        for warehouse in days.mapped('warehouse_id'):
            wh_days = days.filtered(lambda d: d.warehouse_id == warehouse)
            stock = self.env['dist.report.daily.stock'].search([('distributor_day_id', 'in', wh_days.ids)])
            collections = self.env['dist.collection'].read_group(
                [('business_day_id', '=', self.id), ('warehouse_id', '=', warehouse.id)], ['amount:sum'], ['state'])
            states = dict(self.env['dist.collection']._fields['state']._description_selection(self.env))
            sections.append({
                'warehouse': warehouse, 'direction': direction, 'currency': currency, 'days': wh_days, 'stock': stock,
                'totals': {'expected': sum(wh_days.mapped('amount_expected')), 'paid': sum(wh_days.mapped('amount_paid_at_sale')),
                           'credit': sum(wh_days.mapped('amount_retailer_credit')),
                           'handed': sum(wh_days.mapped('amount_handed')),
                           'unexplained': sum(wh_days.mapped('amount_unexplained'))},
                'collections': [(states.get(g['state']), g['amount']) for g in collections],
            })
        return sections
