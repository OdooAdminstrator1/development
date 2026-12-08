# -*- coding: utf-8 -*-
{
    'name': "Presale Quotation",
    'summary': "Item templates, variants and bills of materials "
               "(standalone replica of product.template / product.product / mrp.bom)",
    'description': """
Presale Quotation
=================
    """,
    'author': "Iyad H in AESCO",
    'category': 'Manufacturing',
    'version': '17.0.1.1.0',
    'license': 'LGPL-3',
    # The standard models are never overridden. `sale` (which brings
    # `account`) provides taxes, fiscal positions and the quotation settings
    # of the draft quotations; `production_order` provides production.order.
    'depends': ['base', 'mail', 'uom', 'sale', 'production_order'],
    'data': [
        'security/ir.model.access.csv',
        'security/customer_products_security.xml',
        'data/decimal_precision_data.xml',
        'data/draft_quotation_sequence.xml',
        'views/item_attribute_views.xml',
        'views/item_template_views.xml',
        'views/item_variant_views.xml',
        'views/item_bom_views.xml',
        'views/draft_quotation_views.xml',
        'views/menus.xml',
    ],
    'installable': True,
    'application': True,
}
