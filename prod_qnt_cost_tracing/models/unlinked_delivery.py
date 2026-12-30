from odoo import models, fields, tools


class UnlinkedDelivery(models.Model):
    _name = 'unlinked.delivery'
    _description = 'Unlinked Completed Deliveries'
    _auto = False
    _rec_name = 'name'
    _order = 'date_done desc'

    picking_id = fields.Many2one(
        'stock.picking',
        string='Delivery',
        readonly=True,
    )

    name = fields.Char(
        string='Delivery Reference',
        readonly=True,
    )

    origin = fields.Char(
        string='Source Document',
        readonly=True,
    )

    partner_id = fields.Many2one(
        'res.partner',
        string='Customer',
        readonly=True,
    )

    scheduled_date = fields.Datetime(
        string='Scheduled Date',
        readonly=True,
    )

    date_done = fields.Datetime(
        string='Completion Date',
        readonly=True,
    )

    state = fields.Selection(
        [
            ('done', 'Done'),
        ],
        string='Status',
        readonly=True,
    )

    # def init(self):
    #     tools.drop_view_if_exists(self.env.cr, self._table)

    #     self.env.cr.execute("""
    #         CREATE OR REPLACE VIEW unlinked_delivery AS (
    #             SELECT
    #                 sp.id AS id,
    #                 sp.id AS picking_id,
    #                 sp.name AS name,
    #                 sp.origin AS origin,
    #                 sp.partner_id AS partner_id,
    #                 sp.scheduled_date AS scheduled_date,
    #                 sp.date_done AS date_done,
    #                 sp.state AS state

    #             FROM stock_picking sp

    #             INNER JOIN stock_picking_type spt
    #                 ON spt.id = sp.picking_type_id

    #             WHERE
    #                 spt.code = 'outgoing'
    #                 AND sp.state = 'done'
    #                 AND sp.origin is null

    #                 AND NOT EXISTS (
    #                     SELECT 1
    #                     FROM stock_move sm
    #                     INNER JOIN sale_order_line sol
    #                         ON sol.id = sm.sale_line_id
    #                     WHERE sm.picking_id = sp.id
    #                 )
    #         )
    #     """)

    def init(self):
        tools.drop_view_if_exists(self.env.cr, self._table)

        self.env.cr.execute("""
            CREATE OR REPLACE VIEW unlinked_delivery AS (
SELECT
    sp.id AS id,
    sp.id AS picking_id,
    sp.name AS name,
    sp.origin AS origin,
    sp.partner_id AS partner_id,
    sp.scheduled_date AS scheduled_date,
    sp.date_done AS date_done,
    sp.state AS state
FROM stock_picking sp
INNER JOIN stock_picking_type spt
    ON spt.id = sp.picking_type_id
WHERE
    spt.code = 'outgoing'
    AND sp.state = 'done'
    AND sp.origin IS NULL
    -- not linked to a sale order
    AND NOT EXISTS (
        SELECT 1
        FROM stock_move sm
        INNER JOIN sale_order_line sol
            ON sol.id = sm.sale_line_id
        WHERE sm.picking_id = sp.id
    )
    -- at least one product is not fully returned
    AND EXISTS (
        SELECT 1
        FROM stock_move sm
        LEFT JOIN LATERAL (
            SELECT SUM(sml.quantity_product_uom) AS qty
            FROM stock_move_line sml
            WHERE sml.move_id = sm.id
        ) delivered ON TRUE
        LEFT JOIN LATERAL (
            SELECT SUM(rml.quantity_product_uom) AS qty
            FROM stock_move rm
            INNER JOIN stock_move_line rml
                ON rml.move_id = rm.id
            WHERE rm.origin_returned_move_id = sm.id
              AND rm.state = 'done'
        ) returned ON TRUE
        WHERE sm.picking_id = sp.id
          AND sm.state = 'done'
        GROUP BY sm.product_id
        HAVING SUM(COALESCE(delivered.qty, 0))
             - SUM(COALESCE(returned.qty, 0)) > 0.0001
    )
            )
        """)

    def action_open_delivery(self):
        self.ensure_one()

        return {
            'type': 'ir.actions.act_window',
            'name': 'Delivery',
            'res_model': 'stock.picking',
            'view_mode': 'form',
            'res_id': self.picking_id.id,
            'target': 'current',
        }
