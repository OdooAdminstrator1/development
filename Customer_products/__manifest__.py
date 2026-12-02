# -*- coding: utf-8 -*-
{
    'name': "Draft Products",
    'summary': "Item templates, variants and bills of materials "
               "(standalone replica of product.template / product.product / mrp.bom)",
    'description': """
Draft Products
=================
A self-contained item catalog that mirrors the architecture of Odoo's
``product.template``, ``product.product``, ``mrp.bom`` and ``mrp.bom.line``
without depending on (or touching) the ``product`` / ``mrp`` apps:

* ``x_item.template``  - item templates (delegation parent of variants)
* ``x_item.variant``   - item variants (``_inherits`` the template)
* ``x_item.attribute`` / ``x_item.attribute.value`` - variant attributes
* ``x_item.template.attribute.line`` / ``x_item.template.attribute.value``
  - per-template attribute configuration (extra prices, archived values)
* ``x_item.bom`` / ``x_item.bom.line`` - bills of materials with cycle detection
    """,
    'author': "Iyad H in AESCO",
    'category': 'Manufacturing',
    'version': '17.0.1.0.0',
    'license': 'LGPL-3',
    # Kept minimal on purpose: no dependency on `product` or `mrp`, so the
    # module coexists with (and never overrides) the standard models.
    'depends': ['base', 'mail', 'uom'],
    'data': [
        'security/ir.model.access.csv',
        'security/customer_products_security.xml',
        'data/decimal_precision_data.xml',
        'views/item_attribute_views.xml',
        'views/item_template_views.xml',
        'views/item_variant_views.xml',
        'views/item_bom_views.xml',
        'views/menus.xml',
    ],
    'installable': True,
    'application': True,
}
