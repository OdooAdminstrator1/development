from odoo import _, api, fields, models
from odoo.fields import Command
from odoo.tools import float_compare


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    # Never stored. The "Load Products" button sets it on the client, which runs
    # the onchange below on the unsaved record; the onchange then resets it.
    load_products_trigger = fields.Boolean(
        string='Load Products Trigger', store=False, copy=False)

    @api.onchange('load_products_trigger')
    def _onchange_load_products_trigger(self):
        if not self.load_products_trigger:
            return
        self.load_products_trigger = False
        

        # The button is only offered on new internal transfers.
        if self._origin or self.picking_type_code != 'internal':
            return

        if not self.location_id:
            return self._load_products_warning(
                _('No source location'),
                _('Please select a source location before loading products.'),
            )

        quantities = self._get_location_on_hand_quantities(self.location_id)
        # Replace the lines rather than append, so repeated clicks never
        # create duplicates and old lines never outlive a location change.
        self.move_ids_without_package = [Command.clear()] + [
            Command.create(self._prepare_load_products_move_vals(product, quantity))
            for product, quantity in quantities
        ]
        if not quantities:
            return self._load_products_warning(
                _('No products found'),
                _('There are no products with a positive on-hand quantity in %s.',
                  self.location_id.display_name),
            )

    @api.model
    def _load_products_warning(self, title, message):
        return {'warning': {
            'title': title,
            'message': message,
            'type': 'notification',
        }}

    @api.model
    def _get_location_on_hand_quantities(self, location):
        """Return the on-hand stock of ``location`` and all its child locations.

        :return: list of ``(product, quantity)``, one entry per product, with
                 the quantity in the product's default unit of measure
        """
        groups = self.env['stock.quant']._read_group(
            [('location_id', 'child_of', location.id)],
            groupby=['product_id'],
            aggregates=['quantity:sum'],
        )
        quantity_by_product = {product.id: quantity for product, quantity in groups}
        # A single search gives the standard product order and applies the
        # user's access rules. Archived products can still be in stock.
        products = self.env['product.product'].with_context(active_test=False).search(
            [('id', 'in', list(quantity_by_product))])
        return [
            (product, quantity_by_product[product.id])
            for product in products
            if float_compare(
                quantity_by_product[product.id], 0.0,
                precision_rounding=product.uom_id.rounding,
            ) > 0
        ]

    def _prepare_load_products_move_vals(self, product, quantity):
        """Values of one operation line. Override to add custom fields."""
        self.ensure_one()
        product = product.with_context(lang=self.partner_id.lang or self.env.user.lang)
        return {
            'name': product.partner_ref,
            'description_picking': product._get_description(self.picking_type_id),
            'product_id': product.id,
            'product_uom_qty': quantity,
            'product_uom': product.uom_id.id,
            'location_id': self.location_id.id,
            'location_dest_id': self.location_dest_id.id,
            'picking_type_id': self.picking_type_id.id,
            'company_id': self.company_id.id or self.env.company.id,
            'date': self.scheduled_date or fields.Datetime.now(),
            'date_deadline': self.date_deadline,
        }
