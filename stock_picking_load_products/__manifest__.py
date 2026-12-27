{
    'name': 'Internal Transfer: Load Products from Source Location',
    'version': '17.0.1.0.0',
    'category': 'Inventory/Inventory',
    'summary': 'Fill a new internal transfer with all products on hand in the source location',
    'description': """
Adds a "Load Products" button next to the Source Location of a new internal
transfer. It fills the operations with every product that has a positive
on-hand quantity in that location, child locations included. Nothing is
written to the database until the user saves the transfer.

On internal transfers, the Source and Destination Location fields only offer
locations of type "Internal Location".
""",
    'depends': ['stock'],
    'data': [
        'views/stock_picking_views.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'stock_picking_load_products/static/src/load_products_button/*',
        ],
    },
    'installable': True,
    'application': False,
    'license': 'LGPL-3',
}
